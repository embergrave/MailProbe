# MailProbe

MailProbe sends test email through an authenticated SMTP server. Use the desktop app for a single test or a weighted batch, or the command line to submit an existing MIME message without rewriting its headers or body. No third-party Python packages are required.

## Get started

1. Install Python 3.11 or later with Tkinter.
2. Copy `config.example.ini` to `config.ini` in the repository root and set the SMTP hostname, port, username, and password. If you already have a config, keep it. Never commit it.
3. From the repository root, run `python mailprobe_gui.py`.
4. Open the **Options** gear and use **Test connection** to verify TLS and authentication without sending a message. MailProbe requires verified STARTTLS and does not fall back to plaintext.

## Send a test

**Quick Send:** Choose a template, leave **Use template** on to use its From address or enter an override, then enter **To**. Use comma-separated bare ASCII addresses for multiple recipients. Quick Send sends one message and starts with To blank.

**Advanced:**

1. Include the templates you want and set their relative **Weight**. Selecting a template opens its Header Editor; it does not include it in the run.
2. Set **To** separately for each template receiving copies. Edit **From**, **Subject**, **Cc**, or other headers in the same editor. **Add standard** opens a searchable list; **Add custom** appends an editable name/value row. Changes stay with that template and never modify the source file.
3. Enable attachments and choose **All**, **Random** (one from the random pool per copy), or a specific included template. The attachment gear exposes MIME settings such as disposition and Content-ID.
4. Enter the quantity (1–99) beside **Send**. A template’s weight determines its share of the total. **Options** sets the delay between sends (1 second to 10 minutes).

A template’s explicit **To** is the only source of delivery addresses. **Cc** is part of the message but does not add SMTP recipients. **Bcc** is removed. MailProbe never sends to addresses imported from a source template.

## Save, load, and troubleshoot

- **Save / Load:** Named Advanced setups preserve each template’s headers and To, inclusion, weights, quantity, and attachment choices. Older shared-To setups apply that address only to templates originally included. Missing or changed files are reported; MailProbe will not substitute a same-name file from another folder. Setups do not store SMTP credentials or source file contents.
- **Folders:** Defaults are `templates/` and `attachments/` in the app directory. Change them in **Options**. Templates can be `.eml`, `.mime`, `.html`, or `.htm`; standalone HTML must be UTF-8 and needs an explicit From address. MailProbe only lists direct files.
- **Results:** The Log and Quick Send history distinguish SMTP acceptance from failures. Acceptance is not inbox delivery. **Stop** prevents further attempts but cannot undo acceptance. If the server’s final response is lost, the run stops without retrying; check delivery before retrying yourself.
- **MIME:** Binary attachments default to Base64. Actual 8-bit content requires appropriate server capability. SES may rewrite Date and Message-ID after submission.

## Command line

From the repository root, run `python -m mailprobe` (or add `--debug`). Provide a CRLF MIME file and explicit envelope addresses, review the summary, then type `SEND` to submit. The CLI honors the `[message]` defaults in `config.ini` for source file and envelope sender. Raw MIME examples are in `sample_emails/`.

## Development

`mailprobe_gui.py` is the desktop launcher. App code is in `mailprobe/` and automated tests are in `tests/`. Run `python -m unittest discover -v` from the repository root. Tests use fake SMTP; native Tk tests need a graphical session.

- [UI and behavior specification](docs/MailProbe-UI-and-Behavior-Spec.md)
- [Technical implementation plan](docs/MailProbe-Technical-Implementation-Plan.md)
- [Windows UI audit](docs/MailProbe-Windows-UI-Audit.md)

Licensed under the [MIT License](LICENSE).
