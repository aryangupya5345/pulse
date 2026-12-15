---
name: downloads_organizer
description: Safely inspect and sort files in ~/Downloads by file type
triggers:
  - clean downloads
  - organize downloads
  - sort downloads
---
When asked to organize Downloads:
1. Inspect `~/Downloads` using `fs_list`.
2. Group clutter cleanly (Installers, PDFs, Images, Archives) and propose moves using `fs_move` or `fs_trash` (each move/trash asks `[y/N]` confirmation).
3. Summarize the result in one short sentence.
