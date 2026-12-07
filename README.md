# Quick Redacter

An offline desktop app (macOS first; it also runs anywhere Python and Qt run) for
**bulk-redacting PDFs**, built for batches of EMS patient care reports (PCRs).

* **Fixed areas.** Draw a box once and redact that spot on every page, on a page range,
  on odd or even pages, or only on pages that contain some text (for example
  "PATIENT CARE REPORT").
* **Search rules.** Find a label such as `DOB:` and redact the value next to it. You can
  redact only part of the value, for example just the date, so `Age: 64` stays.
* **Spread.** A value found next to a label is also redacted everywhere else it appears.
  For names, every way of writing the full name is covered, including the middle
  initial: `DOE, JOHN A`, `John A. Doe`, `JOHN DOE` and so on.
  Single words of the name ("John", "Doe") are redacted only inside that patient's own report.
* **Report boundaries.** In a PDF that combines many PCRs, each report is identified by
  an ID on every page, such as the footer UUID in ZOLL RescueNet exports. Page numbers
  can't be used, because "Page X of Y" counts across the whole document.
* **Signatures.** Signature images, and signatures drawn as vector ink, are removed from
  the form's signature sections (SIGNATURES, HIPAA, refusal…), whoever signed. Sections
  continue across page breaks. Signatures elsewhere, such as CREW INFORMATION, are kept
  and listed unticked in Review. Logos repeated on several pages, boxes, section bars
  and signature lines are never touched. A "near a label" mode exists for other forms.
* **Learns the form's labels.** A phrase ending in a colon that repeats across reports
  (for example "Reason for Transport:") is a field label, so a value never swallows the
  start of the next field.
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

## ZOLL RescueNet PCRs

The RescueNet rule set is loaded automatically on first launch. You can also add it with
**Rules → Add ZOLL RescueNet Rules**.

| What | How |
|---|---|
| `Name :` | Redacts the value after the label, stopping before the next field (e.g. "Reason for Transport :"). The full name, in any format (including the top-right page header and the "Printed Name" in the signatures section), is then removed from the whole document. First and last names on their own are removed only within the same PCR. |
| `DOB :` | Redacts only the date; `Age :` stays. The date is removed everywhere else too. |
| `SSN :`, `Phone :` | Redacts the value after the label and every other occurrence, such as a callback number in the narrative. As a safety net, any SSN- or phone-shaped number anywhere is also redacted. |
| `Location:` | The dispatch address: everything in that column from the label down to `Scene Grid Locn:` (usually blank, so not redacted). It's also removed anywhere else it appears. |
| `Address1:`, `Address2:` | The signer's address in the signatures section. |
| Signatures | Everything signature-like inside sections whose grey-bar header matches SIGNATURE, HIPAA, REFUSAL, CONSENT, AUTHORIZATION, RELEASE, VALUABLES or BELONGINGS is removed. That includes a crew member signing in the patient's place. Signatures in other sections (CREW INFORMATION) are kept and listed unticked in Review. The Star of Life and other letterhead repeated on several pages are never touched. |
| Report boundaries | The PCR's UUID in the bottom 20 % of each page. The Rules tab shows how many PCRs were detected, and each page thumbnail shows its PCR number. |

A value must start within 30 pt of its label, so a blank field never reaches across the
page into another column. A multi-line value (an address) is spread only as a whole,
never line by line, so a city line like `WORCESTER` in the dispatch address doesn't
black out the destination hospital's address. Placeholder values (`<None>`, `N/A`,
`Unknown`…) are never spread.

Labels are matched case-insensitively and with or without a space before the colon.
`Name :` only counts when it isn't the end of a longer label, so "Facility Name :" and
"Disp.Cen.Name:" aren't treated as the patient's name.

After adjusting the rules to your exports, use **Rules → Save Rules as Default Template**.

## Example: a batch of PCRs (generic)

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
| Continues on lines below | The value may wrap onto up to N lines that start in the same column (addresses). A line containing a label ends it. |
| Spread | Also redact every other occurrence of each value found, anywhere in the file. |
| …each word on its own | Name mode: redact every way of writing the full name across the whole file, and each part of the name either within the same report or everywhere. Titles and suffixes like Mr/Jr are ignored. |
| Skip all-lowercase | When spreading parts, ignore lowercase occurrences ("will", "may", "mark"). |
| Search pages | Limit where the label is searched for. |

The rule editor shows a live count of matches and the values found while you type.

## What happens when you save

1. The working copy was opened in memory, with form-field values and annotations baked
   into the page content so they can be found and redacted.
2. Each box becomes a real redaction:
   * text glyphs under the box are deleted,
   * image pixels under the box are blanked,
   * vector drawings fully under the box are removed. Signature boxes are sized so pen
     strokes are entirely covered and deleted.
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
   * no redacted value or name variant appears anywhere else, and no name part appears
     anywhere in its own report,
   * no pen strokes remain under signature boxes,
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

The tests generate synthetic PCRs with fake patients: `tests/sample_pdf.py` (generic) and
`tests/sample_rescuenet.py` (RescueNet-style layout).
`*.pdf` is git-ignored so real documents are never committed.

PyMuPDF is pinned below 2.0: 2.x shifts the remaining text on a line after a
redaction. `tests/test_engine.py::test_redaction_does_not_shift_remaining_text`
catches it.

## License

Copyright © 2026 Tech in EMS, Inc. Licensed under the GNU Affero General Public
License v3.0 or later (see `LICENSE`). This is required by PyMuPDF, which is AGPL.
