# Evaluation (audit, December 2026)

Reports, tables and figures from the audit and re-evaluation of AeroPriority:
* `reports/Final_Conclusions.md` — does ROI beat Full Image, and when;
* `reports/Experimental_Results.md` — Tables A–H with figures;
* `reports/Code_Audit.md` — defects found and fixed;
* `reports/Experimental_Methodology.md` — how everything was measured.

The reports were written for the `final_submission/` package. A path written there as `source_code/<x>`
is `<x>` in this repository. The raw trial records (about 20 MB) are in the submission package, not here.
Every table can be regenerated with `tools/analysis.py` from those records, or by re-running
`tools/run_all.sh`.

Dataset: VisDrone2019-DET-val (substitute — NOMAD was not obtainable in the evaluation environment).
