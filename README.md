<img width="1080" height="288" alt="Screenshot_20261209-170924_Chrome" src="https://github.com/user-attachments/assets/dc381bd7-8eff-4096-b4d5-c47288cbdbbf" />


**HTC Hardware & Software Preservation Platform**

H-VAULT is a desktop app that helps the community keep track of, download, and verify HTC firmware, recoveries, kernel sources, SDKs and documentation, so they stay available after HTCdev shuts down on 31 December 2026.

It is written in Python 3.8 with only the standard library (Tkinter + SQLite), so it runs on Windows 7 and newer.

## What it does (version 0.1.3)

- Register existing files with their location, category, device, source URL, notes, size and SHA-256 checksum
- Register one file, many files, or a whole folder at once (category is guessed from the file name)
- Search every record by name, path, URL, notes, hash or device
- Re-verify files to detect changed (CHANGED) or missing (FILE GONE) files
- Remove a record without deleting the real file
- Paste download links as PLANNED records and download them later, with resume, hashing and automatic filing by device and category
- Coverage strip per device: firmware, kernel, recovery, unlock key, nandroid, SDK, docs
- Check any file against the vault by its SHA-256
- Activity log, database backup, export of urls.txt and a hash list
- Imports databases from older H-VAULT versions (0.1.2 and the plain 0.1.3 draft)

## Run it

1. Install Python 3.8.10 (tick "Add Python to PATH").
2. Download `main.py`.
3. Open it in IDLE and press F5, or run `python main.py`.

Your data is saved in `hvault.db` next to `main.py`.

## Also included

`hvault_mirror.py` is a command-line mirror tool: give it a text file of URLs and it downloads them with resume and a SHA-256 manifest.

```
python hvault_mirror.py urls.txt -o vault -j 4
python hvault_mirror.py --verify vault
```

## What is NOT in this repository

This repository contains only the program. It does not contain HTC firmware, SDKs or other HTC files. If you believe something here should not be shared, open an issue and it will be looked at.

## Status

Early development. Versions 0.1.x are improved in place; the version number only changes when the project owner decides so.
