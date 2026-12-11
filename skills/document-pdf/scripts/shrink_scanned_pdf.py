#!/usr/bin/env python3
"""Shrink a scanned PDF for an upload limit (bank portals, KYC forms).

    shrink_scanned_pdf.py <in.pdf> <out.pdf> [--dpi 200] [--threshold 245]
                          [--retry-threshold 160] [--max-black 0.12]

What it does (tested on scanned upload packs):
  1. `pdfimages -list` first. A page whose images are all 1-bit CCITT is already as small as a
     scan gets: re-rendering it as greyscale or JPEG makes the file BIGGER. If every page is
     like that, the script says so and stops (exit 3, nothing written). In a mixed file those
     pages never fall back to JPEG.
  2. Renders each page at 200 dpi with `pdftoppm -gray -aa no -aaVector no -cropbox` (the visible
     crop, so a cropped scan does not regain its hidden margins).
  3. Thresholds at 245 (faint dot-matrix text survives) and writes a CCITT Group 4 TIFF.
  4. If more than 12% of the pixels are black, retries at 160. If still over, that page
     falls back to a greyscale JPEG.
  5. Joins the pages with img2pdf (the CCITT and JPEG data is embedded, not re-encoded).
  6. Prints the before and after size and the choice for each page.

The output name must be new: an existing file is never replaced (exit 2). The script writes to a
unique staging file beside the output and moves it into place only when it is smaller than the input;
otherwise it deletes only that staging file and exits 3.

Exit codes: 0 = smaller file written; 1 = a tool or library failed while running (the message names
it, nothing is left at the output name); 2 = usage error or a missing tool or library (never a
silent pass); 3 = no smaller file written (already CCITT, or the result was not smaller).

Needs poppler (pdftoppm, pdfimages) on PATH, and Pillow and img2pdf. They are imported inside
functions, so the decision logic is testable without them.
"""
import argparse
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile

DEFAULT_DPI = 200
DEFAULT_THRESHOLD = 245
DEFAULT_RETRY_THRESHOLD = 160
DEFAULT_MAX_BLACK = 0.12
JPEG_QUALITY = 60

REQUIRED_TOOLS = ("pdftoppm", "pdfimages")
REQUIRED_MODULES = (("PIL", "pillow"), ("img2pdf", "img2pdf"))


class ShrinkError(Exception):
    """A runtime failure: a tool exited non-zero or produced nothing usable."""


class AlreadyCcitt(Exception):
    """Every page is already a 1-bit CCITT scan: nothing to gain."""


# ---------- pure decision logic (no Pillow, no poppler) ----------

def missing_requirements():
    """Return the names of missing tools and libraries (empty list = all present)."""
    missing = [t for t in REQUIRED_TOOLS if shutil.which(t) is None]
    for module, package in REQUIRED_MODULES:
        if importlib.util.find_spec(module) is None:
            missing.append("python module %s (pip install %s)" % (module, package))
    return missing


def parse_pdfimages_list(text):
    """Parse `pdfimages -list` output into {page: [(enc, bpc), ...]}.

    Columns are found from the header line, so a different poppler column order still works.
    Raises ShrinkError when the header is missing or a data row is malformed: an unreadable
    listing must not read as "no CCITT pages".
    """
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return {}
    header = lines[0].split()
    try:
        i_page, i_enc, i_bpc = header.index("page"), header.index("enc"), header.index("bpc")
        i_type = header.index("type")
    except ValueError:
        raise ShrinkError("cannot read the `pdfimages -list` header: %r" % lines[0])
    pages = {}
    for ln in lines[1:]:
        if set(ln.strip()) <= {"-", " "}:
            continue  # the dashed rule under the header
        cols = ln.split()
        # An [inline] image prints one object token instead of two, so the row can be one token
        # short; the columns this parser reads all come before that one.
        if len(cols) <= max(i_page, i_type, i_bpc, i_enc):
            raise ShrinkError("unsupported `pdfimages -list` row (keep the original): %r" % ln)
        try:
            page = int(cols[i_page])
            bpc = int(cols[i_bpc])
        except ValueError:
            raise ShrinkError("malformed `pdfimages -list` row: %r" % ln)
        if cols[i_type] == "smask":
            continue  # a soft mask is not the page image
        pages.setdefault(page, []).append((cols[i_enc].lower(), bpc))
    return pages


def ccitt_pages(pages):
    """Pages whose every image is already 1-bit CCITT."""
    return {p for p, imgs in pages.items()
            if imgs and all(enc == "ccitt" and bpc == 1 for enc, bpc in imgs)}


def black_ratio_from_histogram(hist, threshold):
    """Share of pixels that would be black (value below threshold) in a 256-bin histogram."""
    total = sum(hist)
    if total <= 0:
        raise ValueError("empty histogram")
    return sum(hist[:threshold]) / total


def decide_page(ratio_at, threshold, retry_threshold, max_black, allow_jpeg=True):
    """Pick how to store one page.

    ratio_at(t) gives the black share at threshold t. Order: threshold, then retry_threshold,
    then a greyscale JPEG. A page that cannot fall back to JPEG keeps the retry threshold.
    Returns (mode, threshold, ratio): mode is "ccitt" or "jpeg" (threshold None for jpeg).
    """
    r1 = ratio_at(threshold)
    if r1 <= max_black:
        return "ccitt", threshold, r1
    r2 = ratio_at(retry_threshold)
    if r2 <= max_black:
        return "ccitt", retry_threshold, r2
    if allow_jpeg:
        return "jpeg", None, r2
    return "ccitt", retry_threshold, r2


def format_size(n):
    return "%.2f MB" % (n / 1e6) if n >= 1e6 else "%.1f KB" % (n / 1e3)


def page_files(directory, prefix="page"):
    """Rendered page images in page order (pdftoppm pads the number to the page count)."""
    pat = re.compile(r"^%s-(\d+)\.png$" % re.escape(prefix))
    found = []
    for name in os.listdir(directory):
        m = pat.match(name)
        if m:
            found.append((int(m.group(1)), os.path.join(directory, name)))
    return [path for _, path in sorted(found)]


# ---------- work (needs poppler, Pillow, img2pdf) ----------

def run(cmd):
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
    except OSError as e:
        raise ShrinkError("%s could not run: %s" % (cmd[0], e))
    if proc.returncode != 0:
        raise ShrinkError("%s failed (exit %d): %s" % (cmd[0], proc.returncode, proc.stderr.strip()))
    return proc.stdout


def shrink(src, tmp_out, dpi, threshold, retry_threshold, max_black, report=print):
    """Build the joined PDF at tmp_out (the caller's staging file). Returns [(page, mode, thr, ratio)]."""
    from PIL import Image  # imported here so the pure logic needs no Pillow
    import img2pdf

    listing = parse_pdfimages_list(run(["pdfimages", "-list", src]))
    already = ccitt_pages(listing)

    with tempfile.TemporaryDirectory(prefix="shrink_pdf_") as work:
        run(["pdftoppm", "-gray", "-aa", "no", "-aaVector", "no", "-cropbox", "-r", str(dpi),
             "-png", src, os.path.join(work, "page")])
        pages = page_files(work)
        if not pages:
            raise ShrinkError("pdftoppm wrote no page images")
        if already >= set(range(1, len(pages) + 1)):  # judged on every rendered page
            raise AlreadyCcitt("every page is already a 1-bit CCITT scan")
        outputs, choices = [], []
        for n, path in enumerate(pages, 1):
            with Image.open(path) as im:
                gray = im.convert("L")
            hist = gray.histogram()
            mode, thr, ratio = decide_page(
                lambda t: black_ratio_from_histogram(hist, t),
                threshold, retry_threshold, max_black, allow_jpeg=n not in already)
            if mode == "ccitt":
                bw = gray.point(lambda p, t=thr: 255 if p >= t else 0).convert("1")
                out = os.path.join(work, "out-%04d.tif" % n)
                bw.save(out, compression="group4", dpi=(dpi, dpi))
            else:
                out = os.path.join(work, "out-%04d.jpg" % n)
                gray.save(out, "JPEG", quality=JPEG_QUALITY, dpi=(dpi, dpi))
            outputs.append(out)
            choices.append((n, mode, thr, ratio))
            report("  page %d: %s%s, %.1f%% black%s" % (
                n, mode, " @%d" % thr if thr is not None else "", ratio * 100,
                " (already CCITT in the source)" if n in already else ""))
        try:
            data = img2pdf.convert(outputs)
        except Exception as e:  # img2pdf raises its own types for a bad image
            raise ShrinkError("img2pdf failed: %s" % e)
        with open(tmp_out, "wb") as f:
            f.write(data)
    return choices


def main(argv=None):
    ap = argparse.ArgumentParser(description="Shrink a scanned PDF for upload (CCITT Group 4).")
    ap.add_argument("src")
    ap.add_argument("dest")
    ap.add_argument("--dpi", type=int, default=DEFAULT_DPI)
    ap.add_argument("--threshold", type=int, default=DEFAULT_THRESHOLD)
    ap.add_argument("--retry-threshold", type=int, default=DEFAULT_RETRY_THRESHOLD)
    ap.add_argument("--max-black", type=float, default=DEFAULT_MAX_BLACK)
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0

    missing = missing_requirements()
    if missing:
        print("ERROR: missing requirements: %s. Nothing was done." % ", ".join(missing),
              file=sys.stderr)
        return 2
    if not os.path.isfile(args.src):
        print("ERROR: input not found: %s" % args.src, file=sys.stderr)
        return 2
    if os.path.realpath(args.src) == os.path.realpath(args.dest):
        print("ERROR: the output must be a different file from the input.", file=sys.stderr)
        return 2
    if os.path.lexists(args.dest):
        print("ERROR: %s exists and is never replaced; name a new version." % args.dest,
              file=sys.stderr)
        return 2
    dest_dir = os.path.dirname(os.path.abspath(args.dest))
    if not os.path.isdir(dest_dir):
        print("ERROR: output folder not found: %s" % dest_dir, file=sys.stderr)
        return 2
    if not (0 < args.retry_threshold <= args.threshold <= 255 and 0 < args.max_black < 1
            and args.dpi > 0):
        print("ERROR: need 0 < retry-threshold <= threshold <= 255, 0 < max-black < 1, dpi > 0.",
              file=sys.stderr)
        return 2

    tmp_out = None
    try:
        before = os.path.getsize(args.src)
        fd, tmp_out = tempfile.mkstemp(prefix=os.path.basename(args.dest) + ".", suffix=".part",
                                       dir=dest_dir)
        os.close(fd)  # this run created tmp_out, so only this run ever deletes it
        choices = shrink(args.src, tmp_out, args.dpi, args.threshold, args.retry_threshold,
                         args.max_black)
        after = os.path.getsize(tmp_out)
        counts = {}
        for _, mode, _, _ in choices:
            counts[mode] = counts.get(mode, 0) + 1
        print("%s -> %s: %s -> %s (%d pages: %s)" % (
            args.src, args.dest, format_size(before), format_size(after), len(choices),
            ", ".join("%d %s" % (v, k) for k, v in sorted(counts.items()))))
        if after >= before:
            print("STOP: the result is not smaller than the input, so it was not written. "
                  "Keep the original.")
            return 3
        try:
            os.link(tmp_out, args.dest)  # fails if the name appeared meanwhile: never replaces
        except FileExistsError:
            print("ERROR: %s appeared while the file was being built and was left alone; "
                  "name a new version." % args.dest, file=sys.stderr)
            return 2
        mask = os.umask(0)
        os.umask(mask)
        os.chmod(args.dest, 0o666 & ~mask)  # mkstemp made the staging file 0600
    except AlreadyCcitt as e:
        print("STOP: %s. Re-rendering as greyscale or JPEG would make the file bigger, so "
              "nothing was written (%s)." % (e, format_size(os.path.getsize(args.src))))
        return 3
    except (ShrinkError, OSError) as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 1
    finally:
        if tmp_out is not None:
            try:
                os.remove(tmp_out)
            except OSError as e:
                print("WARNING: could not remove the staging file %s (%s); delete it by hand."
                      % (tmp_out, e), file=sys.stderr)
    print("Now view the certificate, stamp and receipt pages at readable size before handing "
          "the file over.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
