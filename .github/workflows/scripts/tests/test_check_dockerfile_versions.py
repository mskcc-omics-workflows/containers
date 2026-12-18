"""Self-tests for check_dockerfile_versions.py (stdlib only).

Run: python3 -m unittest discover -s .github/workflows/scripts/tests -v
"""
import contextlib
import io
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_dockerfile_versions as cdv  # noqa: E402

GOOD = """\
FROM ubuntu:24.04
LABEL org.opencontainers.image.vendor="MSKCC-OMICS-WORKFLOWS" \\
      org.opencontainers.image.version="{label}" \\
      org.opencontainers.image.version.python="3.8" \\
      org.opencontainers.image.title="neoantigen-utils-base"
ENV NEOSV_TAG=0.0.4-mskv1
ENV MUTALYZER_TAG=3.1.1-mskv1
ENV NEOANTIGEN_UTILS_TAG={tag}
"""


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "containers").mkdir()
        self.allow = self.root / "allow.txt"
        self.allow.write_text("")

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, name, version, dockerfile):
        d = self.root / "containers" / name / version
        d.mkdir(parents=True)
        if dockerfile is not None:
            (d / "Dockerfile").write_text(textwrap.dedent(dockerfile))

    def run_check(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cdv.run(self.root, self.allow)
        return rc, buf.getvalue()

    def assert_fails(self, needle):
        rc, out = self.run_check()
        self.assertEqual(rc, 1, out)
        self.assertIn(needle, out)
        return out

    # --- passing case -------------------------------------------------------
    def test_correct_dockerfile_passes(self):
        self.add("neoantigen-utils-base", "1.6.4", GOOD.format(label="1.6.4", tag="1.6.4"))
        rc, out = self.run_check()
        self.assertEqual(rc, 0, out)
        self.assertIn("checked 1 version folders: 0 failure(s)", out)

    def test_label_from_arg_and_v_prefix_pass(self):
        self.add("gbcms", "6.3.1", """\
            ARG GBCMS_VERSION=6.3.1
            FROM python:3.11 AS builder
            ARG GBCMS_VERSION
            FROM python:3.11-slim
            ARG GBCMS_VERSION
            LABEL org.opencontainers.image.version=${GBCMS_VERSION}
            """)
        self.add("phylowgs", "v1.5.2-msk", """\
            FROM ubuntu
            LABEL org.opencontainers.image.version="1.5.2-msk"
            ENV PHYLOWGS_TAG="v1.5.2-msk"
            """)
        rc, out = self.run_check()
        self.assertEqual(rc, 0, out)

    def test_other_tool_tags_are_not_compared(self):
        # NEOSV_TAG / MUTALYZER_TAG differ from the folder version by design.
        self.add("neoantigen-utils-base", "1.4.0", """\
            FROM ubuntu
            LABEL org.opencontainers.image.version="1.4.0"
            ENV NEOSV_TAG=0.0.4-mskv1
            ENV MUTALYZER_TAG=3.1.1-mskv1
            """)
        rc, out = self.run_check()
        self.assertEqual(rc, 0, out)

    # --- kills --------------------------------------------------------------
    def test_kill_the_1_6_4_bug(self):
        # Exactly what shipped: folder 1.6.4, label and pin still 1.6.3.
        self.add("neoantigen-utils-base", "1.6.4", GOOD.format(label="1.6.3", tag="1.6.3"))
        out = self.assert_fails("neoantigen-utils-base/1.6.4: label:")
        self.assertIn("neoantigen-utils-base/1.6.4: tag: NEOANTIGEN_UTILS_TAG='1.6.3'", out)

    def test_kill_label_mismatch_only(self):
        self.add("neoantigen-utils-base", "1.6.4", GOOD.format(label="1.6.3", tag="1.6.4"))
        out = self.assert_fails("label: org.opencontainers.image.version='1.6.3' != folder '1.6.4'")
        self.assertNotIn(": tag:", out)

    def test_kill_tag_mismatch_only(self):
        self.add("neoantigen-utils-base", "1.6.4", GOOD.format(label="1.6.4", tag="1.6.3"))
        out = self.assert_fails("tag: NEOANTIGEN_UTILS_TAG='1.6.3' != folder '1.6.4'")
        self.assertNotIn(": label:", out)

    def test_kill_tag_mismatch_exact_name_rule(self):
        self.add("netmhctools", "1.1.2", """\
            FROM ubuntu
            LABEL org.opencontainers.image.version="1.1.2"
            ENV NETMHCTOOLS_TAG 1.1.1
            """)
        self.assert_fails("netmhctools/1.1.2: tag: NETMHCTOOLS_TAG='1.1.1'")

    def test_kill_missing_label(self):
        self.add("foo", "1.0.0", """\
            FROM ubuntu
            LABEL org.opencontainers.image.version.python="1.0.0" \\
                  org.opencontainers.image.title="foo"
            """)
        self.assert_fails("foo/1.0.0: label: missing org.opencontainers.image.version label")

    def test_kill_unresolved_label_variable(self):
        self.add("foo", "1.0.0", """\
            FROM ubuntu
            ARG FOO_VERSION
            LABEL org.opencontainers.image.version=${FOO_VERSION}
            """)
        self.assert_fails("unresolved variable")

    def test_kill_label_from_wrong_arg(self):
        self.add("vardictjava", "1.5.1", """\
            FROM ubuntu
            ARG BUILD_VERSION="0.0.1"
            LABEL org.opencontainers.image.version=${BUILD_VERSION}
            """)
        self.assert_fails("vardictjava/1.5.1: label: org.opencontainers.image.version='0.0.1'")

    def test_kill_folder_without_dockerfile(self):
        self.add("foo", "1.0.0", None)
        self.assert_fails("foo/1.0.0: layout: no Dockerfile in version folder")

    def test_kill_non_version_folder_name(self):
        self.add("foo", "latest", GOOD.format(label="latest", tag="x"))
        self.assert_fails("foo/latest: layout: version folder 'latest' is not a version-like name")

    def test_kill_empty_tree(self):
        self.assert_fails("no containers/<name>/<version>/ folders found")

    # --- allow-list ---------------------------------------------------------
    def test_allowlist_downgrades_to_warning(self):
        self.add("oncokb", "3.4.1", 'FROM x\nLABEL org.opencontainers.image.version="1.0.0"\n')
        self.allow.write_text("oncokb/3.4.1 label  # legacy\n")
        rc, out = self.run_check()
        self.assertEqual(rc, 0, out)
        self.assertIn("WARN (allow-listed) oncokb/3.4.1: label:", out)

    def test_allowlist_is_per_kind(self):
        # Allow-listing the label must not hide a tag mismatch in the same folder.
        self.add("neoantigen-utils-base", "1.6.4", GOOD.format(label="1.6.3", tag="1.6.3"))
        self.allow.write_text("neoantigen-utils-base/1.6.4 label\n")
        self.assert_fails("FAIL neoantigen-utils-base/1.6.4: tag:")

    def test_kill_stale_allowlist_entry(self):
        self.add("oncokb", "3.4.1", 'FROM x\nLABEL org.opencontainers.image.version="3.4.1"\n')
        self.allow.write_text("oncokb/3.4.1 label\n")
        self.assert_fails("stale entry 'oncokb/3.4.1 label'")


if __name__ == "__main__":
    unittest.main()
