# Quick Redacter

An offline desktop app (macOS first; it also runs anywhere Python and Qt run) for
**bulk-redacting PDFs**, built for batches of EMS patient care reports (PCRs).

* **Fixed areas.** Draw a box once and redact that spot on every page, on a page range,
  on odd or even pages, or only on pages that contain some text (for example
  "PATIENT CARE REPORT").
* **Search rules.** Find a label such as `DOB:` and redact the value next to it. You can
  redact only part of the value, for example just the date, so `Age: 64` stays.
* **Spread.** A value found next to a label is also redacted everywhere else it appears.
  With name splitting on, `DOE, JOHN` in a header also removes "John" and "Doe" from
  the narrative.
* **Page-by-page preview.** Pending boxes are drawn over each page. **Show Result** (R)
  renders the page exactly as it will be saved.
* **Review list.** Every match is listed. Untick one, or click its box on the page, to
  keep that text (for example the verb "will" when a patient is named Will).
* **True redaction.** Text under a box is deleted from the file, and image pixels under a
  box are overwritten in the image data. The black box is not just painted on top.
* **Scrubbing and verification.** On save, the app strips everything else that can carry
  PHI, then re-opens the output and checks it (see "What happens when you save").
* **Never touches the network.** See [Privacy and offline guarantees](#privacy-and-offline-guarantees).

## Install and run

```bash
./scripts/build_macos_app.sh
```

This creates `dist/Quick Redacter.app`. Copy it to `/Applications`. The build is the
only step that downloads anything (Python packages); the app itself is fully offline.

To run from source instead:

```bash
./scripts/run.sh
```

## Example: a batch of PCRs

1. **Open PDF…** (⌘O), or drag the PDF onto the window or the Dock icon.
2. **Rules → Add EMS Starter Rules.** This adds two rules:
   * *Patient name*: finds `Patient Name:` / `Last Name:` / `First Name:` / `Middle:`,
     redacts the words after the label up to the next label, then spreads each part
     of the name across the whole document.
   * *Date of birth*: finds `DOB:` / `Date of Birth:`, redacts only the date (the age next
     to it stays), and spreads the date.
3. Add rules for your ePCR's layout. For example, if every page header reads
   `Patient: DOE, JOHN`, use the **Find** tab: type `Patient:` and click
   **Redact value after…**. Turn on **Spread** and **each word on its own**.
   A fixed-position header can instead be a **Draw Box** (B) area on all pages.
4. Check the **Review** tab and page through with **Show Result** on.
5. **Rules → Save Template…** (or **Save Rules as Default Template**) so the next batch
   from the same ePCR system takes one click. Templates hold only rules, never
   document content.
6. **Save Redacted…** (⌘S). The original file is never modified. After saving you get
   a verification report.

### Rule options (search rules)

| Option | Meaning |
|---|---|
| Find / Regex / Match case | The label or text to look for. Plain text tolerates extra spaces. |
| Redact: matched text | Redact exactly the matched text (SSNs, a known name, a phone number…). |
| Redact: words after the label | Take words on the same line after the label. Stops at the max word count, at a gap larger than *max gap*, at the next label (a word ending in `:` or another match of the same pattern), or at *Stop before*. |
| Only redact | A regex applied to the value; only that part is redacted. The **Dates** button fills in a date pattern. |
| Box to the right / below / custom offset | A fixed-size box positioned relative to the label. Use for values in odd layouts. |
| Spread | Also redact every other occurrence of each value found, anywhere in the file. |
| …each word on its own | Also spread each part of the value (for names). Titles and suffixes like Mr/Jr are ignored. |
| Skip all-lowercase | When spreading parts, ignore lowercase occurrences ("will", "may", "mark"). |
| Search pages | Limit where the label is searched for. |

The rule editor shows a live count of matches and the values found while you type.

## What happens when you save

1. The working copy was opened in memory, with form-field values and annotations baked
   into the page content so they can be found and redacted.
2. Each box becomes a real redaction:
   * text glyphs under the box are deleted,
   * image pixels under the box are blanked,
   * vector drawings fully under the box are removed.
3. These are removed from the whole document:
   * metadata (title, author…) and XMP,
   * bookmarks,
   * attachments and embedded files,
   * JavaScript, links and thumbnails,
   * hidden (invisible) text,
   * leftover form data.
4. Optional **flatten**: every page becomes an image. This is the strongest guarantee,
   but text can no longer be selected or searched.
5. The file is written with full garbage collection, so no orphaned copies of the old
   page content remain.
6. The output is re-opened and verified:
   * no glyph remains under any box,
   * no redacted value or name part appears anywhere else,
   * no metadata, annotations, form fields, attachments or bookmarks remain.

## Command line (batch)

```bash
.venv/bin/quick-redacter-cli -t my-epcr-template.json reports/*.pdf -o redacted/
```

It prints only counts and pass/fail, never document text. It exits with code 2 if any
file needs review.

## Privacy and offline guarantees

* No networking code. On startup the app also disables Python's socket connect and DNS
  functions, so any accidental network call fails.
* The macOS bundle leaves out Qt's networking module (QtNetwork) and the TUIO touch
  plugin, which listens on UDP.
* Document data is kept in memory and never written to temp files or logs. The app
  saves only a rules template, and only when you ask.

## Important: HIPAA de-identification

Removing name and date of birth is **not** de-identification under HIPAA Safe Harbor.
Many PCR fields are still identifiers, for example:

* addresses (incident and home),
* phone numbers, SSN, MRN or insurance numbers,
* incident/dispatch dates and incident numbers,
* signatures.

Add a rule or area for each identifier you need removed. Presets exist for SSN, phone
numbers and email addresses.

## Limitations

* Searching needs a text layer. Scanned PDFs can only use area boxes; the app warns
  when a PDF has no text.
* Matching works within a line. A value split across two lines needs a box rule.
* A box that only partly covers a vector drawing removes that drawing only if it is
  fully covered. Use **flatten** if that matters.

## Development

```bash
.venv/bin/python -m pytest -q
```

The tests generate synthetic PCRs with fake patients (`tests/sample_pdf.py`).
`*.pdf` is git-ignored so real documents are never committed.

PyMuPDF is pinned below 2.0: 2.x shifts the remaining text on a line after a
redaction. `tests/test_engine.py::test_redaction_does_not_shift_remaining_text`
catches it.

## License

Copyright © 2026 Tech in EMS, Inc. Licensed under the GNU Affero General Public
License v3.0 or later (see `LICENSE`). This is required by PyMuPDF, which is AGPL.
