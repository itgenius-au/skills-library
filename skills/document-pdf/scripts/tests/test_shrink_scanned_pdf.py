"""Offline tests for shrink_scanned_pdf.py. The decision logic needs no Pillow or poppler.
The Pillow and end-to-end tests skip cleanly when those tools are absent (CI installs none)."""
import contextlib
import importlib.util
import io
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(SCRIPTS, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


s = load("shrink_scanned_pdf")

HAVE_PIL = importlib.util.find_spec("PIL") is not None
HAVE_IMG2PDF = importlib.util.find_spec("img2pdf") is not None
HAVE_POPPLER = bool(shutil.which("pdftoppm") and shutil.which("pdfimages"))

HEADER = ("page   num  type   width height color comp bpc  enc interp  object ID x-ppi y-ppi "
          "size ratio\n"
          "--------------------------------------------------------------------------------------------\n")
CCITT_ROW = "%4d %5d image    1700  2200  gray    1   1  ccitt  no        %d  0   200   200 25.1K  0.7%%\n"
JPEG_ROW = "%4d %5d image    1700  2200  gray    1   8  jpeg   no        %d  0   200   200  310K  8.3%%\n"
SMASK_ROW = "%4d %5d smask    1700  2200  gray    1   8  image  no        %d  0   200   200  100K  2.0%%\n"


def listing(*rows):
    return HEADER + "".join(rows)


class ParseAndDetect(unittest.TestCase):
    def test_all_ccitt_detected(self):
        pages = s.parse_pdfimages_list(listing(CCITT_ROW % (1, 0, 5), CCITT_ROW % (2, 1, 6)))
        self.assertEqual(s.ccitt_pages(pages), {1, 2})

    def test_positive_control_jpeg_page_is_not_ccitt(self):
        pages = s.parse_pdfimages_list(listing(CCITT_ROW % (1, 0, 5), JPEG_ROW % (2, 1, 6)))
        self.assertEqual(s.ccitt_pages(pages), {1})

    def test_page_with_ccitt_and_jpeg_is_not_ccitt(self):
        pages = s.parse_pdfimages_list(listing(CCITT_ROW % (1, 0, 5), JPEG_ROW % (1, 1, 6)))
        self.assertEqual(s.ccitt_pages(pages), set())

    def test_smask_ignored(self):
        pages = s.parse_pdfimages_list(listing(CCITT_ROW % (1, 0, 5), SMASK_ROW % (1, 1, 6)))
        self.assertEqual(s.ccitt_pages(pages), {1})

    def test_ccitt_but_not_one_bit_is_not_flagged(self):
        row = "   1     0 image    1700  2200  gray    1   8  ccitt  no        5  0   200   200 25.1K  0.7%\n"
        self.assertEqual(s.ccitt_pages(s.parse_pdfimages_list(listing(row))), set())

    def test_inline_image_row_one_token_short_still_parses(self):
        inline = "   1     0 image    1700  2200  gray    1   1  ccitt  no     [inline]   200   200 25.1K  0.7%\n"
        pages = s.parse_pdfimages_list(listing(inline, JPEG_ROW % (2, 1, 6)))
        self.assertEqual(s.ccitt_pages(pages), {1})
        self.assertEqual(sorted(pages), [1, 2])

    def test_row_too_short_for_the_columns_we_read_fails_closed(self):
        with self.assertRaises(s.ShrinkError):
            s.parse_pdfimages_list(HEADER + "   1     0 image    1700\n")

    def test_empty_listing_is_no_pages(self):
        self.assertEqual(s.parse_pdfimages_list(""), {})
        self.assertEqual(s.parse_pdfimages_list(HEADER), {})

    def test_bad_header_fails_closed(self):
        with self.assertRaises(s.ShrinkError):
            s.parse_pdfimages_list("garbage output\n1 2 3\n")

    def test_malformed_row_fails_closed(self):
        with self.assertRaises(s.ShrinkError):
            s.parse_pdfimages_list(HEADER + "   x     0 image\n")


class Decision(unittest.TestCase):
    @staticmethod
    def ratios(r245, r160):
        table = {245: r245, 160: r160}
        calls = []

        def ratio_at(t):
            calls.append(t)
            return table[t]
        return ratio_at, calls

    def test_light_page_uses_first_threshold_only(self):
        f, calls = self.ratios(0.05, 0.01)
        self.assertEqual(s.decide_page(f, 245, 160, 0.12), ("ccitt", 245, 0.05))
        self.assertEqual(calls, [245])

    def test_heavy_page_retries_at_160(self):
        f, calls = self.ratios(0.30, 0.08)
        self.assertEqual(s.decide_page(f, 245, 160, 0.12), ("ccitt", 160, 0.08))
        self.assertEqual(calls, [245, 160])

    def test_still_heavy_falls_back_to_jpeg(self):
        f, _ = self.ratios(0.40, 0.25)
        self.assertEqual(s.decide_page(f, 245, 160, 0.12), ("jpeg", None, 0.25))

    def test_already_ccitt_page_never_goes_jpeg(self):
        f, _ = self.ratios(0.40, 0.25)
        self.assertEqual(s.decide_page(f, 245, 160, 0.12, allow_jpeg=False), ("ccitt", 160, 0.25))

    def test_exactly_at_limit_stays_ccitt(self):
        f, _ = self.ratios(0.12, 0.0)
        self.assertEqual(s.decide_page(f, 245, 160, 0.12)[0], "ccitt")

    def test_black_ratio_from_histogram(self):
        hist = [0] * 256
        hist[0] = 10     # black
        hist[200] = 10   # grey: black at 245, not at 160
        hist[255] = 80   # white
        self.assertAlmostEqual(s.black_ratio_from_histogram(hist, 245), 0.20)
        self.assertAlmostEqual(s.black_ratio_from_histogram(hist, 160), 0.10)
        with self.assertRaises(ValueError):
            s.black_ratio_from_histogram([0] * 256, 245)

    def test_size_format_and_page_order(self):
        self.assertEqual(s.format_size(1_300_000), "1.30 MB")
        self.assertEqual(s.format_size(25_100), "25.1 KB")
        with tempfile.TemporaryDirectory() as d:
            for name in ("page-10.png", "page-02.png", "page-01.png", "other.png"):
                open(os.path.join(d, name), "w").close()
            self.assertEqual([os.path.basename(p) for p in s.page_files(d)],
                             ["page-01.png", "page-02.png", "page-10.png"])


class MissingTools(unittest.TestCase):
    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = s.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_missing_poppler_is_exit_2_with_message(self):
        with mock.patch.object(s.shutil, "which", return_value=None):
            code, _, err = self.run_main(["in.pdf", "out.pdf"])
        self.assertEqual(code, 2)
        self.assertIn("pdftoppm", err)
        self.assertIn("pdfimages", err)
        self.assertIn("Nothing was done", err)

    def test_missing_python_modules_named(self):
        with mock.patch.object(s.shutil, "which", return_value="/usr/bin/x"), \
                mock.patch.object(s.importlib.util, "find_spec", return_value=None):
            code, _, err = self.run_main(["in.pdf", "out.pdf"])
        self.assertEqual(code, 2)
        self.assertIn("img2pdf", err)
        self.assertIn("pillow", err)

    def test_missing_input_is_exit_2(self):
        with mock.patch.object(s, "missing_requirements", return_value=[]):
            code, _, err = self.run_main(["/nonexistent/in.pdf", "out.pdf"])
        self.assertEqual(code, 2)
        self.assertIn("input not found", err)

    def test_same_in_and_out_refused_even_via_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            p, link = os.path.join(d, "a.pdf"), os.path.join(d, "link.pdf")
            open(p, "wb").write(b"%PDF")
            os.symlink(p, link)
            with mock.patch.object(s, "missing_requirements", return_value=[]):
                self.assertEqual(self.run_main([p, p])[0], 2)
                code, _, _ = self.run_main([p, link])
            self.assertEqual(code, 2)
            self.assertEqual(open(p, "rb").read(), b"%PDF")

    def test_existing_output_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.pdf"), os.path.join(d, "b.pdf")
            open(a, "wb").write(b"%PDF")
            open(b, "wb").write(b"previous result")
            with mock.patch.object(s, "missing_requirements", return_value=[]):
                code, _, err = self.run_main([a, b])
            self.assertEqual(code, 2)
            self.assertIn("never replaced", err)
            self.assertEqual(open(b, "rb").read(), b"previous result")

    def test_missing_output_folder_is_exit_2(self):
        with tempfile.TemporaryDirectory() as d:
            a = os.path.join(d, "a.pdf")
            open(a, "wb").write(b"%PDF")
            with mock.patch.object(s, "missing_requirements", return_value=[]):
                code, _, err = self.run_main([a, os.path.join(d, "nope", "b.pdf")])
        self.assertEqual(code, 2)
        self.assertIn("output folder", err)

    @staticmethod
    def current_umask():
        mask = os.umask(0)
        os.umask(mask)
        return mask

    def fake_shrink(self, size):
        def fn(src, tmp_out, *a, **k):
            open(tmp_out, "wb").write(b"x" * size)
            return [(1, "ccitt", 245, 0.05)]
        return fn

    def test_smaller_result_is_moved_into_place_with_no_leftovers(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.pdf"), os.path.join(d, "b.pdf")
            open(a, "wb").write(b"y" * 1000)
            with mock.patch.object(s, "missing_requirements", return_value=[]), \
                    mock.patch.object(s, "shrink", self.fake_shrink(100)):
                code, out, _ = self.run_main([a, b])
            self.assertEqual(code, 0)
            self.assertIn("readable size", out)
            self.assertEqual(os.stat(b).st_mode & 0o777, 0o666 & ~self.current_umask())
            self.assertEqual(sorted(os.listdir(d)), ["a.pdf", "b.pdf"])

    def test_not_smaller_result_writes_nothing_and_exits_3(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.pdf"), os.path.join(d, "b.pdf")
            open(a, "wb").write(b"y" * 1000)
            with mock.patch.object(s, "missing_requirements", return_value=[]), \
                    mock.patch.object(s, "shrink", self.fake_shrink(1000)):
                code, out, _ = self.run_main([a, b])
            self.assertEqual(code, 3)
            self.assertIn("not written", out)
            self.assertEqual(os.listdir(d), ["a.pdf"])

    def test_output_created_during_the_build_is_left_alone(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.pdf"), os.path.join(d, "b.pdf")
            open(a, "wb").write(b"y" * 1000)

            def racing_shrink(src, tmp_out, *args, **kw):
                open(tmp_out, "wb").write(b"x" * 100)
                open(b, "wb").write(b"someone else's file")  # appears mid-build
                return [(1, "ccitt", 245, 0.05)]
            with mock.patch.object(s, "missing_requirements", return_value=[]), \
                    mock.patch.object(s, "shrink", racing_shrink):
                code, _, err = self.run_main([a, b])
            self.assertEqual(code, 2)
            self.assertIn("left alone", err)
            self.assertEqual(open(b, "rb").read(), b"someone else's file")
            self.assertEqual(sorted(os.listdir(d)), ["a.pdf", "b.pdf"])

    def test_unwritable_staging_is_exit_1_not_a_traceback(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.pdf"), os.path.join(d, "b.pdf")
            open(a, "wb").write(b"%PDF")
            with mock.patch.object(s, "missing_requirements", return_value=[]), \
                    mock.patch.object(s.tempfile, "mkstemp", side_effect=PermissionError("denied")):
                code, _, err = self.run_main([a, b])
            self.assertEqual(code, 1)
            self.assertIn("denied", err)

    def test_img2pdf_failure_is_exit_1_and_leaves_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.pdf"), os.path.join(d, "b.pdf")
            open(a, "wb").write(b"%PDF")
            img = os.path.join(d, "page-1.png")
            fake_pil, fake_i2p = mock.MagicMock(), mock.MagicMock()
            fake_i2p.convert.side_effect = Exception("bad image")
            fake_pil.Image.open.return_value.__enter__.return_value.convert.return_value \
                .histogram.return_value = [0] * 255 + [100]  # a blank white page
            with mock.patch.object(s, "missing_requirements", return_value=[]), \
                    mock.patch.object(s, "run", return_value=listing(JPEG_ROW % (1, 0, 5))), \
                    mock.patch.object(s, "page_files", return_value=[img]), \
                    mock.patch.dict(sys.modules, {"img2pdf": fake_i2p, "PIL": fake_pil,
                                                  "PIL.Image": fake_pil.Image}):
                code, _, err = self.run_main([a, b])
            self.assertEqual(code, 1)
            self.assertIn("img2pdf failed: bad image", err)
            self.assertEqual(os.listdir(d), ["a.pdf"])

    def test_mkstemp_staging_name_is_unique_so_other_part_files_survive(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.pdf"), os.path.join(d, "b.pdf")
            open(a, "wb").write(b"%PDF")
            open(b + ".part", "wb").write(b"someone else's")
            with mock.patch.object(s, "missing_requirements", return_value=[]), \
                    mock.patch.object(s, "shrink", side_effect=s.ShrinkError("boom")):
                code, _, err = self.run_main([a, b])
            self.assertEqual(code, 1)
            self.assertEqual(open(b + ".part", "rb").read(), b"someone else's")
            self.assertEqual(sorted(os.listdir(d)), ["a.pdf", "b.pdf.part"])

    def test_bad_arguments_exit_2(self):
        with mock.patch.object(s, "missing_requirements", return_value=[]), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(s.main(["only-one-arg"]), 2)

    def test_already_ccitt_stops_with_exit_3_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.pdf"), os.path.join(d, "b.pdf")
            open(a, "wb").write(b"%PDF")
            with mock.patch.object(s, "missing_requirements", return_value=[]), \
                    mock.patch.object(s, "run", return_value=listing(CCITT_ROW % (1, 0, 5))), \
                    mock.patch.object(s, "page_files", return_value=["p1.png"]), \
                    mock.patch.dict(sys.modules, {"img2pdf": mock.Mock(), "PIL": mock.Mock(),
                                                  "PIL.Image": mock.Mock()}):
                code, out, _ = self.run_main([a, b])
            self.assertEqual(code, 3)
            self.assertIn("bigger", out)
            self.assertEqual(os.listdir(d), ["a.pdf"])

    def test_render_command_uses_the_expected_flags_and_the_cropbox(self):
        calls = []

        def fake_run(cmd):
            calls.append(cmd)
            return listing(CCITT_ROW % (1, 0, 5)) if cmd[0] == "pdfimages" else ""
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(s, "run", fake_run), \
                    mock.patch.object(s, "page_files", return_value=["p1.png"]), \
                    mock.patch.dict(sys.modules, {"img2pdf": mock.Mock(), "PIL": mock.Mock(),
                                                  "PIL.Image": mock.Mock()}):
                with self.assertRaises(s.AlreadyCcitt):
                    s.shrink(os.path.join(d, "a.pdf"), os.path.join(d, "o"), 200, 245, 160, 0.12)
        render = [c for c in calls if c[0] == "pdftoppm"][0]
        self.assertEqual(render[1:9], ["-gray", "-aa", "no", "-aaVector", "no", "-cropbox",
                                       "-r", "200"])
        self.assertEqual(calls[0][:2], ["pdfimages", "-list"])

    def test_image_less_page_is_not_mistaken_for_all_ccitt(self):
        # page 1 is vector (no row in pdfimages -list), page 2 is a CCITT scan
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.pdf"), os.path.join(d, "b.pdf")
            open(a, "wb").write(b"%PDF")
            fake_pil = mock.MagicMock()
            with mock.patch.object(s, "missing_requirements", return_value=[]), \
                    mock.patch.object(s, "run", return_value=listing(CCITT_ROW % (2, 0, 5))), \
                    mock.patch.object(s, "page_files", return_value=["p1.png", "p2.png"]), \
                    mock.patch.dict(sys.modules, {"img2pdf": mock.Mock(), "PIL": fake_pil,
                                                  "PIL.Image": fake_pil.Image}):
                fake_pil.Image.open.side_effect = RuntimeError("reached page processing")
                with self.assertRaises(RuntimeError):
                    s.shrink(a, b, 200, 245, 160, 0.12)

    def test_tool_failure_is_exit_1(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.pdf"), os.path.join(d, "b.pdf")
            open(a, "wb").write(b"%PDF")
            with mock.patch.object(s, "missing_requirements", return_value=[]), \
                    mock.patch.object(s, "run", side_effect=s.ShrinkError("pdfimages failed")), \
                    mock.patch.dict(sys.modules, {"img2pdf": mock.Mock(), "PIL": mock.Mock(),
                                                  "PIL.Image": mock.Mock()}):
                code, _, err = self.run_main([a, b])
            self.assertEqual(code, 1)
            self.assertIn("pdfimages failed", err)
            self.assertEqual(os.listdir(d), ["a.pdf"])


@unittest.skipUnless(HAVE_PIL and HAVE_IMG2PDF and HAVE_POPPLER,
                     "needs Pillow, img2pdf and poppler")
class EndToEndShrink(unittest.TestCase):
    def make_scan(self, path, pages):
        """A greyscale-JPEG 'scan' PDF: page 1 light text, others as given (dark fill ratio)."""
        import img2pdf
        from PIL import Image, ImageDraw
        files = []
        for i, dark in enumerate(pages, 1):
            im = Image.new("L", (850, 1100), 255)
            draw = ImageDraw.Draw(im)
            if dark:
                draw.rectangle([0, 0, 850, int(1100 * dark)], fill=40)
            else:
                for y in range(100, 1000, 90):
                    draw.rectangle([100, y, 700, y + 8], fill=120)  # faint text lines
            f = os.path.join(os.path.dirname(path), "scan%d.jpg" % i)
            im.save(f, "JPEG", quality=95, dpi=(100, 100))
            files.append(f)
        with open(path, "wb") as fh:
            fh.write(img2pdf.convert(files))

    def test_shrinks_and_reports_choices(self):
        with tempfile.TemporaryDirectory() as d:
            src, dest = os.path.join(d, "in.pdf"), os.path.join(d, "out.pdf")
            self.make_scan(src, [0, 0.5])  # page 2 is half dark: JPEG fallback
            lines = []
            choices = s.shrink(src, dest, 200, 245, 160, 0.12, report=lines.append)
            import subprocess
            listing_out = subprocess.run(["pdfimages", "-list", dest], capture_output=True,
                                         text=True).stdout
            pages = s.parse_pdfimages_list(listing_out)
            self.assertEqual(pages[1], [("ccitt", 1)])  # G4 data passed through, not re-encoded
            self.assertEqual(pages[2][0][0], "jpeg")
            self.assertLess(os.path.getsize(dest), os.path.getsize(src))
            self.assertEqual([c[1] for c in choices], ["ccitt", "jpeg"])
            self.assertEqual(choices[0][2], 245)
            self.assertTrue(os.path.getsize(dest) > 0)
            self.assertEqual(len(lines), 2)
            # the output is a real 2-page PDF
            info = subprocess.run(["pdfinfo", dest], capture_output=True, text=True).stdout
            self.assertIn("Pages:           2", info)


if __name__ == "__main__":
    unittest.main()
