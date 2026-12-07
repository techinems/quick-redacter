"""Command-line batch redaction using a saved rule template.

    quick-redacter-cli --template rules.json input.pdf [more.pdf ...] [-o OUTDIR] [--flatten]

Output files are written as ``<name>-redacted.pdf``. Exit code 0 means every
file passed verification, 2 means at least one needs review.
"""

from __future__ import annotations

import argparse
import os
import sys

from .offline import enforce_offline


def main(argv: list[str] | None = None) -> int:
    enforce_offline()
    from .engine import (OutputOptions, RedactionSession, active_hits, find_hits, verify_output,
                         write_redacted)
    from .rules import load_template_full

    ap = argparse.ArgumentParser(prog="quick-redacter-cli", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pdfs", nargs="+")
    ap.add_argument("-t", "--template", required=True, help="rule template (.json) saved from the app")
    ap.add_argument("-o", "--outdir", help="output folder (default: next to each input)")
    ap.add_argument("--flatten", action="store_true", help="also rasterize every page")
    ap.add_argument("--dpi", type=int, default=200)
    args = ap.parse_args(argv)

    rules, segmentation = load_template_full(args.template)
    worst = 0
    for src in args.pdfs:
        base = os.path.splitext(os.path.basename(src))[0] + "-redacted.pdf"
        out = os.path.join(args.outdir or os.path.dirname(os.path.abspath(src)), base)
        session = RedactionSession(src)
        try:
            session.set_segmentation(segmentation)
            found = find_hits(session, rules)
            hits = active_hits(found)  # e.g. crew signatures are kept
            kept = [h for h in found if h.default_off]
            write_redacted(session, hits, out, OutputOptions(flatten=args.flatten, flatten_dpi=args.dpi))
        finally:
            session.close()
        report = verify_output(out, hits, kept)
        # Print only counts and check names, never document text, to keep
        # PHI out of terminal scrollback and logs.
        status = "PASSED" if report.ok else "NEEDS REVIEW"
        print(f"{os.path.basename(src)} -> {out}: {len(hits)} redactions ({len(kept)} kept by rule), "
              f"verification {status}")
        for c in report.checks:
            if not c.ok:
                print(f"  ✘ {c.name} ({len(c.details)} item(s); open the output in the app to review)")
        if not report.ok:
            worst = 2
    return worst


if __name__ == "__main__":
    sys.exit(main())
