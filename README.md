# MailProbe

MailProbe sends test messages from existing MIME or HTML files through an authenticated SMTP connection. Use the desktop window to send a single message or a weighted batch. Use the CLI to submit raw MIME without changing its headers or body.

## Get started

1. Install Python 3.11 or later with Tkinter/ttk. MailProbe has no pip dependencies.
2. Copy `config.example.ini` to `config.ini` in the folder where you launch MailProbe. Set the SMTP hostname, port, username, and password. Keep your existing `config.ini` if you have one, and don't commit it.
3. From the MailProbe folder, run `python mailprobe_gui.py`.
4. In **Options**, check the SMTP settings. **Test connection** verifies the server certificate and authenticates without submitting a message. MailProbe requires verified STARTTLS; it doesn't fall back to plaintext.

## Desktop

- **Quick Send:** Choose a template, leave **Use template** on to use its From address (or enter your own), and enter an explicit To. Put multiple bare ASCII addresses on one line, separated by commas. Quick Send always submits one message, and its To is blank on launch.
- **Advanced:** Include the templates you want, give them relative weights, and set the quantity (1–99). Editing a template's headers doesn't include it in the batch. Use **To (all emails)** for the destination; Cc is display-only and Bcc is stripped. Choose **All**, **Random** (one random fixture per copy), or an included template for each enabled attachment. Base64 is the default for binary files. Actual 8-bit body bytes require the server's 8BITMIME capability.
- **Options:** Choose shared Templates and Attachments folders, set the delay between attempts, or enable sanitized diagnostic details. Save to apply. SMTP overrides stay in this session. The default folders `templates/` and `attachments/` are in the app folder. MailProbe lists direct files only; templates can be `.eml`, `.mime`, `.html`, or `.htm`. Standalone HTML must be UTF-8 and needs an explicit From address.
- **Save/Load:** Named Advanced setups restore file choices, weights, recipient entry, and edits on explicit Load. They don't store SMTP credentials or source file contents. If a file is missing or has changed since saving, MailProbe won't substitute a same-name file from another folder.
- **Log and history:** Server acceptance is not inbox delivery. Stop prevents further attempts but cannot undo what the server already accepted. If the final response is lost after transmitting DATA, MailProbe reports unknown acceptance, stops the batch, and doesn't retry. SES may replace Date and Message-ID after submission.

Bundled desktop samples are in `templates/`. Add your own source templates and fixtures in Options. MailProbe does not change those files.

## CLI

Run `python mailprobe.py` from the folder containing your `config.ini`, or add `--debug` for extra diagnostics. Then enter the CRLF MIME file and explicit envelope addresses. Review the summary and type `SEND` to submit. The CLI continues to honor the existing `[message]` defaults for file and envelope sender. Samples: `sample_emails/basic.eml`, `sample_emails/auto-generated.eml`, and `sample_emails/multipart.eml`.

## Verification

Run `python -m unittest discover -v`. Tests use fake SMTP; Tk widget tests require a graphical display. Windows high-DPI and layout should also be checked on a Windows display.

Licensed under the [MIT License](LICENSE).
