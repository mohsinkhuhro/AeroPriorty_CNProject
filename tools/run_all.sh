#!/usr/bin/env bash
# Reproduce every experiment in final_submission/experiments (run as root on Linux).
#   tools/run_all.sh <visdrone_val_dir> <orig_v1_project_dir> <results_dir> [part]
# part = content | timed1 | timed2 | all   (default all)
set -euo pipefail
VAL=${1:?VisDrone2019-DET-val directory}
V1=${2:?directory of the unmodified v1 project}
OUT=${3:?results directory}
PART=${4:-all}
HERE=$(cd "$(dirname "$0")" && pwd)
PY=${PYTHON:-python3}
mkdir -p "$OUT"
if [[ $PART == content || $PART == all ]]; then
  $PY "$HERE/content_pass.py" --images "$VAL/images" --annotations "$VAL/annotations" --out "$OUT/content_pass.jsonl"
  $PY "$HERE/select_frames.py" "$OUT/content_pass.jsonl" "$VAL/annotations" "$OUT/frames.json" 20 2026
fi
if [[ $PART == timed1 || $PART == all ]]; then
  $PY "$HERE/experiment_runner.py" --phase main --frames "$OUT/frames.json" --nframes 20 --runs 5 --out "$OUT/rt"
  $PY "$HERE/experiment_runner.py" --phase v1 --frames "$OUT/frames.json" --nframes 8 --runs 3 --out "$OUT/rt" --v1-project "$V1"
fi
if [[ $PART == timed2 || $PART == all ]]; then
  $PY "$HERE/experiment_runner.py" --phase sweep --frames "$OUT/frames.json" --nframes 8 --runs 3 --out "$OUT/rt"
  $PY "$HERE/experiment_runner.py" --phase ablation --frames "$OUT/frames.json" --nframes 8 --runs 3 --out "$OUT/rt"
  $PY "$HERE/experiment_runner.py" --phase timevar --frames "$OUT/frames.json" --nframes 8 --runs 3 --out "$OUT/rt"
  $PY "$HERE/v1_as_reported.py" "$V1" "$OUT/frames.json" 8 "$OUT/rt/v1_as_reported.jsonl"
fi
