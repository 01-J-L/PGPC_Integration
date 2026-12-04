"""Perf phase 5: shrink the site's own theme images (never student uploads).

    py scripts/optimize_theme_images.py --backup "C:\\pgpc_image_backup"          (dry run)
    py scripts/optimize_theme_images.py --backup "C:\\pgpc_image_backup" --apply

Rules
  * Only website/static/images/ (uploads/ is skipped) and website/static/logopgpc.png.
  * Every file it would change is first copied to --backup (outside the project).
  * Same file names and extensions; nothing is deleted.
  * JPEG: longest side max 1600 px, quality 80, EXIF rotation applied, colour profile kept.
  * A ".jpg" that actually holds PNG data becomes a real JPEG only if it has no transparency.
  * PNG: lossless re-compression only, and only when the pixels are proven identical.
  * A file is replaced only when the new one is at least 10 % smaller.
  * Files under 100 KB and receipt.jpg are left as they are.
"""

import argparse
import io
import os
import shutil
import sys

from PIL import Image, ImageChops, ImageOps

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, 'website', 'static')
IMAGES = os.path.join(STATIC, 'images')
EXTRA = [os.path.join(STATIC, 'logopgpc.png')]
MAX_SIDE = 1600
QUALITY = 80
MIN_SAVING = 0.10
MIN_BYTES = 100 * 1024              # small files: too little to gain for a re-encode
SKIP = {'receipt.jpg'}              # may be used on printed receipts: left untouched


def targets():
    for dirpath, dirnames, files in os.walk(IMAGES):
        dirnames[:] = [d for d in dirnames if d.lower() != 'uploads']
        for f in sorted(files):
            p = os.path.join(dirpath, f)
            if (f.lower().endswith(('.jpg', '.jpeg', '.png')) and f not in SKIP
                    and os.path.getsize(p) >= MIN_BYTES):
                yield p
    for p in EXTRA:
        if os.path.exists(p):
            yield p


def _opaque(im):
    if im.mode in ('RGBA', 'LA') or (im.mode == 'P' and 'transparency' in im.info):
        alpha = im.convert('RGBA').getchannel('A')
        return alpha.getextrema() == (255, 255)
    return True


def as_jpeg(im):
    icc = im.info.get('icc_profile')
    im = ImageOps.exif_transpose(im)
    if im.mode != 'RGB':
        im = im.convert('RGB')
    if max(im.size) > MAX_SIDE:
        im.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    buf = io.BytesIO()
    kw = dict(format='JPEG', quality=QUALITY, optimize=True, progressive=True)
    if icc:
        kw['icc_profile'] = icc
    im.save(buf, **kw)
    return buf.getvalue(), im.size


def as_lossless_png(im):
    buf = io.BytesIO()
    im.save(buf, format='PNG', optimize=True)
    data = buf.getvalue()
    again = Image.open(io.BytesIO(data))
    a, b = im.convert('RGBA'), again.convert('RGBA')
    if a.size != b.size or ImageChops.difference(a, b).getbbox() is not None:
        return None                       # not pixel-identical: do not use
    return data


def plan_one(path):
    raw = open(path, 'rb').read()
    im = Image.open(io.BytesIO(raw))
    im.load()
    ext = os.path.splitext(path)[1].lower()
    if ext in ('.jpg', '.jpeg'):
        if im.format != 'JPEG' and not _opaque(im):
            return None, 'kept: %s data with transparency in a .jpg' % im.format
        data, size = as_jpeg(im)
        note = 'JPEG q%d %dx%d' % (QUALITY, size[0], size[1])
        if im.format != 'JPEG':
            note += ' (was %s data)' % im.format
    else:
        data = as_lossless_png(im)
        if data is None:
            return None, 'kept: lossless PNG not pixel-identical'
        note = 'PNG lossless (pixel-identical)'
    if len(data) > len(raw) * (1 - MIN_SAVING):
        return None, 'kept: saving under 10 %'
    return data, note


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--backup', required=True, help='folder OUTSIDE the project for the originals')
    ap.add_argument('--apply', action='store_true')
    args = ap.parse_args()
    backup = os.path.abspath(args.backup)
    if backup.startswith(ROOT + os.sep) or backup == ROOT:
        sys.exit('The backup folder must be outside the project.')
    before = after = 0
    for path in targets():
        rel = os.path.relpath(path, STATIC)
        size = os.path.getsize(path)
        data, note = plan_one(path)
        before += size
        after += len(data) if data else size
        if data:
            print('%-45s %7d KB -> %6d KB  %s' % (rel, size // 1024, len(data) // 1024, note))
            if args.apply:
                dst = os.path.join(backup, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                if not os.path.exists(dst):
                    shutil.copy2(path, dst)
                with open(path, 'wb') as fh:
                    fh.write(data)
    print('\nTotal: %.1f MB -> %.1f MB%s' % (before / 1048576, after / 1048576,
                                               '' if args.apply else '  (dry run, nothing written)'))


if __name__ == '__main__':
    main()
