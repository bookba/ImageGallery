#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""แกลเลอรี่รูปภาพ: เปิดดูรูปจากโฟลเดอร์ในเครื่องผ่านเบราว์เซอร์

วิธีใช้:  python gallery.py            เปิดโฟลเดอร์ล่าสุด
          python gallery.py "D:\\รูป"   เปิดโฟลเดอร์นี้ทันที
ทำงานเฉพาะในเครื่องนี้ (127.0.0.1) ไม่ส่งรูปออกไปไหน
ถ้าติดตั้ง Pillow ไว้ (py -m pip install pillow) ภาพย่อจะสร้างเร็วขึ้นมากและเก็บแคชไว้
"""
import hashlib, io, json, os, re, shutil, string, subprocess, sys, tempfile, threading, time, urllib.parse, urllib.request, webbrowser, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    if os.environ.get('GALLERY_NO_PILLOW'):
        raise ImportError
    from PIL import Image, ImageOps
    HAS_PIL = True
    RESAMPLE = getattr(Image, 'Resampling', Image).BILINEAR
except Exception:
    HAS_PIL = False

HERE = os.path.dirname(os.path.abspath(__file__))
TYPES = {'.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.jfif': 'image/jpeg', '.png': 'image/png',
         '.gif': 'image/gif', '.webp': 'image/webp', '.avif': 'image/avif', '.bmp': 'image/bmp',
         '.svg': 'image/svg+xml', '.ico': 'image/x-icon'}
DATA = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.join(os.path.expanduser('~'), '.cache'), 'ImageGallery')
THUMBS = os.path.join(DATA, 'thumbs')
PREFS = os.path.join(DATA, 'prefs.json')
THUMB = 400
PORT0 = int(os.environ.get('GALLERY_PORT') or 8765)
SKIP = {'System Volume Information', 'desktop.ini', 'Thumbs.db', '$RECYCLE.BIN'}


def is_img(name):
    return os.path.splitext(name)[1].lower() in TYPES


def hidden(e):
    n = e.name
    if n.startswith(('.', '$')) or n in SKIP:
        return True
    try:
        a = getattr(e.stat(follow_symlinks=False), 'st_file_attributes', 0)
    except OSError:
        return True
    return bool(a & 0x6)  # hidden or system on Windows


def clean(p):
    p = (p or '').strip().strip('"\'').strip()
    if not p:
        return ''
    p = os.path.expandvars(os.path.expanduser(p))
    if re.fullmatch(r'[A-Za-z]:', p):
        p += '\\'
    return os.path.abspath(p)


def places():
    h = os.path.expanduser('~')
    out = []
    for name, sub in (('รูปภาพ', 'Pictures'), ('เดสก์ท็อป', 'Desktop'), ('ดาวน์โหลด', 'Downloads'),
                      ('เอกสาร', 'Documents'), ('รูปภาพ (OneDrive)', os.path.join('OneDrive', 'Pictures')),
                      ('เดสก์ท็อป (OneDrive)', os.path.join('OneDrive', 'Desktop'))):
        p = os.path.join(h, sub)
        if os.path.isdir(p):
            out.append({'name': name, 'path': p, 'kind': 'place'})
    out.append({'name': 'โฟลเดอร์ผู้ใช้', 'path': h, 'kind': 'place'})
    if os.name == 'nt':
        import ctypes
        m = ctypes.windll.kernel32.GetLogicalDrives()
        for i, c in enumerate(string.ascii_uppercase):
            if m >> i & 1:
                out.append({'name': 'ไดรฟ์ %s:' % c, 'path': c + ':\\', 'kind': 'drive'})
    else:
        out.append({'name': 'ราก /', 'path': '/', 'kind': 'drive'})
    return out


def crumbs(p):
    out = []
    while True:
        out.append({'name': os.path.basename(p) or p.rstrip('\\/') or p, 'path': p})
        q = os.path.dirname(p)
        if q == p:
            break
        p = q
    return out[::-1]


def list_dir(raw):
    p = clean(raw)
    if not p:
        return {'path': '', 'title': 'คอมพิวเตอร์นี้', 'parent': None, 'crumbs': [], 'dirs': places(), 'images': []}
    select = None
    if os.path.isfile(p):
        select, p = os.path.basename(p), os.path.dirname(p)
    if not os.path.isdir(p):
        raise LookupError('ไม่พบโฟลเดอร์ ' + p)
    dirs, imgs = [], []
    with os.scandir(p) as it:
        for e in it:
            try:
                if hidden(e):
                    continue
                if e.is_dir():
                    try:
                        mt = int(e.stat().st_mtime)
                    except OSError:
                        mt = 0
                    dirs.append({'name': e.name, 'path': e.path, 'mtime': mt})
                elif is_img(e.name):
                    st = e.stat()
                    imgs.append({'name': e.name, 'path': e.path, 'size': st.st_size, 'mtime': int(st.st_mtime)})
            except OSError:
                pass
    par = os.path.dirname(p)
    return {'path': p, 'title': os.path.basename(p) or p, 'parent': '' if par == p else par,
            'crumbs': crumbs(p), 'dirs': dirs, 'images': imgs, 'select': select}


def first_image(p, depth=1):
    if not p:
        return None
    try:
        with os.scandir(p) as it:
            ents = sorted((e for e in it if not hidden(e)), key=lambda e: e.name.lower())
    except OSError:
        return None
    for e in ents:
        try:
            if is_img(e.name) and e.is_file():
                return e.path
        except OSError:
            pass
    if depth:
        for e in ents[:12]:
            try:
                if e.is_dir():
                    r = first_image(e.path, depth - 1)
                    if r:
                        return r
            except OSError:
                pass
    return None


_tlock = threading.Semaphore(4)


def make_thumb(path):
    st = os.stat(path)
    key = hashlib.sha1(('%s|%d|%d|%d' % (path, st.st_mtime_ns, st.st_size, THUMB)).encode('utf-8', 'surrogatepass')).hexdigest()
    f = os.path.join(THUMBS, key[:2], key + '.jpg')
    try:
        with open(f, 'rb') as h:
            return h.read()
    except OSError:
        pass
    with _tlock, Image.open(path) as src:
        src.draft('RGB', (THUMB, THUMB))  # JPEG decodes at reduced size: much faster
        im = ImageOps.exif_transpose(src)
        w, h = im.size
        k = THUMB / max(1, min(w, h))
        if k < 1:
            im = im.resize((max(1, round(w * k)), max(1, round(h * k))), RESAMPLE, reducing_gap=2.0)
        if im.mode in ('RGBA', 'LA', 'P', 'PA'):
            im = im.convert('RGBA')
            bg = Image.new('RGB', im.size, (35, 35, 37))
            bg.paste(im, mask=im.split()[3])
            im = bg
        elif im.mode != 'RGB':
            im = im.convert('RGB')
        b = io.BytesIO()
        im.save(b, 'JPEG', quality=82)
        data = b.getvalue()
    try:
        os.makedirs(os.path.dirname(f), exist_ok=True)
        tmp = '%s.%d.tmp' % (f, threading.get_ident())
        with open(tmp, 'wb') as h:
            h.write(data)
        os.replace(tmp, f)
    except OSError:
        pass
    return data


_plock = threading.Lock()


def load_prefs():
    try:
        with open(PREFS, encoding='utf-8') as h:
            return json.load(h)
    except Exception:
        return {}


def save_prefs(obj):
    with _plock:
        os.makedirs(DATA, exist_ok=True)
        tmp = PREFS + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as h:
            json.dump(obj, h, ensure_ascii=False)
        os.replace(tmp, PREFS)


# ---------- automatic update from GitHub ----------
# update.json (next to this file) names the repository; VERSION holds this copy's version. On start, and every 6 hours while
# running, the VERSION file on GitHub is compared with ours. A newer version is downloaded as the repository zip, checked,
# and copied over the program files (the old files are kept in %LOCALAPPDATA%\ImageGallery\backup). Photos, thumbnails and
# settings are never touched. Turn it off in the page (gallery side bar) or with  gallery.py --no-update
UPD_SETTINGS = os.path.join(DATA, 'update-settings.json')
RAW = os.environ.get('GALLERY_UPDATE_RAW') or 'https://raw.githubusercontent.com'   # override only for testing
CODELOAD = os.environ.get('GALLERY_UPDATE_ZIP') or 'https://codeload.github.com'
UPD = {'state': 'idle', 'latest': None, 'error': None, 'checked': 0, 'updated_from': None}
_ulock = threading.Lock()


def read_text(name, default=''):
    try:
        with open(os.path.join(HERE, name), encoding='utf-8-sig') as h:
            return h.read().strip()
    except Exception:
        return default


VERSION = read_text('VERSION', '0')


def upd_conf():
    try:
        c = json.loads(read_text('update.json', '{}'))
    except ValueError:
        c = {}
    repo = str(c.get('repo') or '')
    branch = str(c.get('branch') or 'main')
    ok = re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo) and re.fullmatch(r'[A-Za-z0-9_./-]+', branch)
    return (repo, branch) if ok else (None, None)


def upd_auto():
    try:
        with open(UPD_SETTINGS, encoding='utf-8') as h:
            return bool(json.load(h).get('auto', True))
    except Exception:
        return True


def upd_set_auto(on):
    os.makedirs(DATA, exist_ok=True)
    with open(UPD_SETTINGS, 'w', encoding='utf-8') as h:
        json.dump({'auto': bool(on)}, h)


def vtuple(v):
    return tuple(int(x) for x in re.findall(r'\d+', v or '0')[:4]) or (0,)


def fetch(url, limit, timeout=15):
    req = urllib.request.Request(url, headers={'User-Agent': 'ImageGallery-updater', 'Cache-Control': 'no-cache'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError('ไฟล์ใหญ่ผิดปกติ')
    return data


def upd_check(timeout=8):
    repo, branch = upd_conf()
    if not repo:
        UPD.update(state='off', error='ยังไม่ได้ตั้งที่เก็บโปรแกรมบน GitHub')
        return None
    try:
        v = fetch(RAW + '/%s/%s/VERSION?t=%d' % (repo, branch, time.time()), 64, timeout).decode('utf-8-sig').strip()
        UPD.update(latest=v, checked=time.time(), error=None)
        if UPD['state'] in ('idle', 'error', 'off', 'current', 'available'):
            UPD['state'] = 'available' if vtuple(v) > vtuple(VERSION) else 'current'
        return v
    except Exception as e:
        UPD.update(error='ตรวจหาเวอร์ชันใหม่ไม่ได้ (%s)' % (getattr(e, 'reason', None) or e), checked=time.time())
        if UPD['state'] in ('idle', 'off'):
            UPD['state'] = 'error'
        return None


def upd_install():
    """download the newer version and copy it over the program files; returns the new version or raises"""
    with _ulock:
        repo, branch = upd_conf()
        if not repo:
            raise ValueError('ยังไม่ได้ตั้งที่เก็บโปรแกรมบน GitHub')
        UPD['state'] = 'downloading'
        data = fetch(CODELOAD + '/%s/zip/refs/heads/%s' % (repo, branch), 200 * 1024 * 1024, 60)
        z = zipfile.ZipFile(io.BytesIO(data))
        files = {}
        for info in z.infolist():
            parts = info.filename.replace('\\', '/').split('/')
            rel = parts[1:]   # drop the "<repo>-<branch>/" folder GitHub puts first
            if info.is_dir() or not rel or not rel[-1]:
                continue
            if any(x in ('', '.', '..') or ':' in x for x in rel) or rel[0].startswith('.'):
                continue
            files['/'.join(rel)] = info
        need = {'gallery.py', 'index.html', 'VERSION'}
        if not need <= set(files):
            raise ValueError('ไฟล์ที่ดาวน์โหลดมาไม่ครบ')
        newv = z.read(files['VERSION']).decode('utf-8-sig').strip()
        if vtuple(newv) <= vtuple(VERSION):
            UPD['state'] = 'current'
            return None
        src = z.read(files['gallery.py'])
        compile(src, 'gallery.py', 'exec')   # refuse a broken download before touching anything
        UPD['state'] = 'installing'
        bak = os.path.join(DATA, 'backup', re.sub(r'[^0-9A-Za-z.]', '_', VERSION))
        for rel, info in files.items():
            dst = os.path.join(HERE, *rel.split('/'))
            body = z.read(info)
            if rel.lower() == 'gallery.bat':
                # a running .bat file must not change under cmd.exe: put the new one next to it; Gallery.bat swaps it in as it exits
                try:
                    with open(dst, 'rb') as h:
                        if h.read() == body:
                            continue
                except OSError:
                    pass
                dst += '.new'
            elif os.path.isfile(dst):
                with open(dst, 'rb') as h:
                    old = h.read()
                if old == body:
                    continue
                b = os.path.join(bak, *rel.split('/'))
                os.makedirs(os.path.dirname(b), exist_ok=True)
                with open(b, 'wb') as h:
                    h.write(old)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp = dst + '.part'
            with open(tmp, 'wb') as h:
                h.write(body)
            os.replace(tmp, dst)
        UPD.update(state='restart', latest=newv, error=None)
        return newv


def relaunch(extra):
    """start the freshly installed gallery.py in this same window and pass on its exit code"""
    args = [a for a in sys.argv[1:] if a not in ('--no-browser', '--updated-from')] + extra
    env = dict(os.environ, GALLERY_UPDATED_FROM=VERSION)
    sys.exit(subprocess.call([sys.executable, os.path.join(HERE, 'gallery.py')] + args, env=env))


def upd_loop():
    while True:
        time.sleep(6 * 3600)
        if UPD['state'] not in ('downloading', 'installing', 'restart'):
            upd_check()


# AI detail model (ESRGAN-slim x4, MIT licence) and TensorFlow.js, shipped in the ai folder next to this file
AI_FILES = {
    '/ai/tf.min.js': 'text/javascript; charset=utf-8',
    '/ai/x4/esrgan-slim-x4.json': 'application/json',
}


class Handler(BaseHTTPRequestHandler):
    server_version = 'ImageGallery/1'

    def log_message(self, *a):
        pass

    def host_ok(self):
        return (self.headers.get('Host') or '').lower() in self.server.hosts

    def send(self, code, body=b'', ctype='text/plain; charset=utf-8', cache='no-store', extra=None):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', cache)
        self.send_header('X-Content-Type-Options', 'nosniff')
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def js(self, obj, code=200):
        self.send(code, json.dumps(obj, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')

    def do_GET(self):
        if not self.host_ok():
            return self.send(403, b'forbidden')
        u = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        r = u.path
        try:
            if r in ('/', '/index.html'):
                with open(os.path.join(HERE, 'index.html'), 'rb') as h:
                    return self.send(200, b'<!doctype html>\n' + h.read(), 'text/html; charset=utf-8')
            if r in AI_FILES:
                f = os.path.join(HERE, *r.strip('/').split('/'))
                if not os.path.isfile(f):
                    return self.send(404, b'not found')
                with open(f, 'rb') as h:
                    return self.send(200, h.read(), AI_FILES[r], 'public, max-age=604800')
            if r == '/api/ping':
                return self.js({'app': 'image-gallery', 'pillow': HAS_PIL, 'version': 1, 'appVersion': VERSION})
            if r == '/api/update':
                repo, _ = upd_conf()
                return self.js(dict(UPD, current=VERSION, auto=upd_auto(), repo=repo))
            if r == '/api/places':
                return self.js(places())
            if r == '/api/prefs':
                return self.js(load_prefs())
            if r == '/api/list':
                try:
                    return self.js(list_dir(q.get('path', '')))
                except PermissionError:
                    return self.js({'error': 'ไม่มีสิทธิ์เปิดโฟลเดอร์นี้'}, 403)
                except LookupError as e:
                    return self.js({'error': str(e)}, 404)
                except OSError:
                    return self.js({'error': 'เปิดโฟลเดอร์นี้ไม่ได้'}, 404)
            if r == '/api/img':
                return self.file(clean(q.get('path', '')))
            if r == '/api/thumb':
                return self.thumb(clean(q.get('path', '')))
            if r == '/api/cover':
                p = first_image(clean(q.get('path', '')))
                if not p:
                    return self.send(404)
                if HAS_PIL and not p.lower().endswith(('.svg', '.ico')):
                    return self.thumb(p, 'private, max-age=600')
                return self.send(302, extra={'Location': '/api/img?' + urllib.parse.urlencode({'path': p})})
            self.send(404, b'not found')
        except (ConnectionError, TimeoutError):
            pass

    do_HEAD = do_GET

    def file(self, p):
        if not (p and is_img(p) and os.path.isfile(p)):
            return self.send(404)
        self.send_response(200)
        self.send_header('Content-Type', TYPES[os.path.splitext(p)[1].lower()])
        self.send_header('Content-Length', str(os.path.getsize(p)))
        self.send_header('Cache-Control', 'private, max-age=86400')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if p.lower().endswith('.svg'):
            self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'")
        self.end_headers()
        if self.command != 'HEAD':
            with open(p, 'rb') as h:
                shutil.copyfileobj(h, self.wfile, 256 * 1024)

    def thumb(self, p, cache='private, max-age=31536000, immutable'):
        if not (HAS_PIL and p and is_img(p) and os.path.isfile(p)) or p.lower().endswith(('.svg', '.ico')):
            return self.send(404)
        try:
            data = make_thumb(p)
        except Exception:
            return self.send(415)
        self.send(200, data, 'image/jpeg', cache)

    def do_POST(self):
        if not self.host_ok() or self.headers.get('X-Gallery') != '1':
            return self.send(403)
        r = urllib.parse.urlsplit(self.path).path
        if r == '/api/update/auto':
            upd_set_auto(urllib.parse.urlsplit(self.path).query == 'on=1')
            return self.js({'auto': upd_auto()})
        if r == '/api/update/check':
            upd_check()
            return self.js(dict(UPD, current=VERSION))
        if r == '/api/update/install':
            try:
                v = upd_install()
            except Exception as e:
                UPD.update(state='error', error='อัปเดตไม่สำเร็จ: %s' % e)
                return self.js(dict(UPD, current=VERSION), 500)
            if v:
                threading.Timer(0.5, self.server.shutdown).start()   # main() then starts the new version
            return self.js(dict(UPD, current=VERSION))
        if r != '/api/prefs':
            return self.send(404)
        n = int(self.headers.get('Content-Length') or 0)
        if n > 200000:
            return self.send(413)
        try:
            obj = json.loads(self.rfile.read(n).decode('utf-8'))
        except ValueError:
            return self.send(400)
        save_prefs(obj)
        self.js({'ok': True})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != 'nt'  # on Windows this would let two programs share a port

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def say(*a):
    try:
        print(*a, flush=True)
    except Exception:
        pass


def open_browser(port, start):
    url = 'http://127.0.0.1:%d/' % port
    if start:
        url += '?' + urllib.parse.urlencode({'path': start})
    threading.Timer(0.4, webbrowser.open, (url,)).start()
    return url


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    start = clean(args[0]) if args else ''
    no_browser = '--no-browser' in sys.argv
    UPD['updated_from'] = os.environ.pop('GALLERY_UPDATED_FROM', None)
    # automatic update before anything starts: quick check, install, then run the new copy in this window
    if upd_auto() and '--no-update' not in sys.argv and not UPD['updated_from'] and upd_conf()[0]:
        v = upd_check(timeout=4)
        if v and vtuple(v) > vtuple(VERSION):
            say('กำลังอัปเดตเป็นเวอร์ชัน %s ...' % v)
            try:
                if upd_install():
                    say('อัปเดตเสร็จแล้ว กำลังเปิดโปรแกรมใหม่')
                    relaunch([])
            except Exception as e:
                say('อัปเดตไม่สำเร็จ ใช้เวอร์ชันเดิมต่อไป (%s)' % e)
                UPD.update(state='error', error='อัปเดตไม่สำเร็จ: %s' % e)
    srv = None
    for port in range(PORT0, PORT0 + 20):
        try:
            srv = Server(('127.0.0.1', port), Handler)
            break
        except OSError:
            if port == PORT0:
                try:
                    with urllib.request.urlopen('http://127.0.0.1:%d/api/ping' % port, timeout=1) as r:
                        if json.load(r).get('app') == 'image-gallery':
                            open_browser(port, start)
                            say('แกลเลอรี่เปิดอยู่แล้ว กำลังเปิดหน้าเว็บให้')
                            return
                except Exception:
                    pass
    if not srv:
        say('หาพอร์ตว่างไม่ได้')
        return
    srv.hosts = {'127.0.0.1:%d' % port, 'localhost:%d' % port}
    url = 'http://127.0.0.1:%d/' % port
    if not no_browser:
        url = open_browser(port, start)
    say('แกลเลอรี่รูปภาพ ทำงานอยู่ที่ ' + url)
    say('ภาพย่อแบบเร็ว (Pillow): ' + ('เปิดใช้' if HAS_PIL else 'ยังไม่มี ติดตั้งได้ด้วยคำสั่ง  py -m pip install pillow'))
    say('เวอร์ชัน ' + VERSION + ('  (อัปเดตจาก %s แล้ว)' % UPD['updated_from'] if UPD['updated_from'] else ''))
    say('ปิดหน้าต่างนี้ หรือกด Ctrl+C เพื่อหยุดโปรแกรม')
    if upd_conf()[0] and '--no-update' not in sys.argv:
        if UPD['state'] == 'idle':
            threading.Thread(target=upd_check, daemon=True).start()
        threading.Thread(target=upd_loop, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        return
    srv.server_close()
    if UPD['state'] == 'restart':   # "update now" from the page: run the new version on the same port
        say('อัปเดตเสร็จแล้ว กำลังเปิดโปรแกรมใหม่')
        relaunch(['--no-browser'])


if __name__ == '__main__':
    main()
