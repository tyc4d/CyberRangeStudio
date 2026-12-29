# CyberRange ACL Paper — Compile Instructions

This folder contains a complete, Overleaf-compilable ACL-formatted paper.

## Files
- `main.tex` — the paper (preamble, abstract, Sections 1–9, Contributions, bibliography). Figures are drawn as self-contained **pgfplots/TikZ** charts — no external image files are needed.
- `references.bib` — the 10 references, cited from the body with natbib `\citep{}`.
- `acl.sty` — official ACL style file.
- `acl_natbib.bst` — ACL bibliography style (author–year).
- `acl_latex.tex`, `custom.bib` — the original ACL template scaffold (not needed to compile `main.tex`, kept for reference).

## Compile on Overleaf
1. Create a new Overleaf project (New Project → Upload Project, or start from the "ACL conference" template).
2. Upload every file in this folder — at minimum `main.tex`, `references.bib`, `acl.sty`, and `acl_natbib.bst`.
3. In Overleaf, set the **main document** to `main.tex` (Menu → Main document).
4. **Compiler: XeLaTeX (required).** The title is in Traditional Chinese (基於生成式 AI 的紅隊場景自動建置與驗證系統), which pdfLaTeX cannot render. Set **Menu → Settings → Compiler → XeLaTeX**. The preamble uses `fontspec` + `xeCJK` with `\setCJKmainfont{Noto Serif CJK TC}`; the Noto Serif/Sans CJK fonts ship with Overleaf's TeX Live, so no extra install is needed. The charts use **pgfplots** (`\usepackage{pgfplots}` + `\pgfplotsset{compat=1.18}`), also included on Overleaf. The first compile is a little slower while TikZ renders the plots and the CJK font loads.
5. Click **Recompile**. Overleaf runs the needed XeLaTeX → BibTeX → XeLaTeX → XeLaTeX passes automatically. If you compile locally, run:
   ```
   xelatex main
   bibtex main
   xelatex main
   xelatex main
   ```

### CJK font notes / fallbacks
- If `Noto Serif CJK TC` is not found, try the font-family form `\setCJKmainfont{Noto Serif CJK TC}[...]`, or substitute another installed CJK face: `Noto Sans CJK TC`, `AR PL UMing TW`, or (macOS) `PingFang TC`.
- **pdfLaTeX fallback.** If the `xeCJK` setup ever fights `acl.sty`, revert to pdfLaTeX: comment out the Chinese `\title{...}` line, uncomment the English fallback `\title{...}` just above it, and in the preamble swap `fontspec`/`xeCJK`/`\setCJKmainfont` back to `\usepackage{times}`, `\usepackage[T1]{fontenc}`, `\usepackage[utf8]{inputenc}`.

## Anonymous vs. camera-ready
- `main.tex` uses `\usepackage[final]{acl}`, which produces the **camera-ready (non-anonymous)** look — correct here because the paper has a "Contributions of Each Member" section.
- For an **anonymous review** submission, change that line to `\usepackage[review]{acl}`.
- `\usepackage[preprint]{acl}` gives a non-anonymous version with page numbers.

## Things to check / fill in
- **Contributions table has placeholders.** The `\author{}` block is set (Yu-Chen Tsai, National Yang Ming Chiao Tung University, advisor Chun-Ying Huang), but the "Contributions of Each Member" table still lists `[Member A]`…`[Member D]` and keeps the source's "fill in the real member names" note. Fill in the real members (or trim the table if the work is solo) before submitting.
- **Figure 1** is a placeholder box ("diagram not included in the source export"); drop in the real pipeline diagram with `\includegraphics` when available.
