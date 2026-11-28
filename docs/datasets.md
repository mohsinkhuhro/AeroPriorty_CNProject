# Dataset setup and attribution

Put acquired files under a separate data directory. The default layout is `data/<dataset>/`, or pass a root explicitly. The scanner reads annotation metadata and image headers for the selected subset. Images are decoded one at a time during evaluation.

```bash
aeropriority datasets
aeropriority datasets --dataset nomad --root /path/to/NOMAD --limit 8
aeropriority datasets --dataset afo --root /path/to/AFO --all
```

The dashboard's Sender section accepts the same dataset roots and lets you switch modality or choose an AFO split. Missing paths and annotation issues appear in the scan results. An intentional subset can produce missing-image messages if its annotation file still references the entire release.

## NOMAD

Use the official Drive link in the repository. The native image layout is `images/Actor001/Actor001_a10/Actor001_a10_f0001.jpg`. The published `annotations/annotations.json` is a Detectron2 list of per-image records. The actual release stores basenames in `file_name`, dimensions, and nested `annotations`. It uses `bbox_mode=1` for absolute XYWH and stores visibility strings such as `"80"`. The loader also handles mode 0 for XYXY. It resolves the native actor and distance folders, converts the boxes to XYXY, and preserves visibility. For a deliberately resized release preview, box scales derive from the declared and decoded widths and heights.

The included subset contains the eight files listed in `data/nomad/annotations/annotations.json`. These are 2000 × 1125 Google Drive previews of the official 5472 × 3078 frames, with the corresponding unmodified annotation records. The loader scales ground truth to the files actually transmitted. All eight come from Actor001 at 10 m and are intended for smoke testing.

Credit Arturo Miguel Russell Bernal, Walter Scheirer, and Jane Cleland-Huang. “NOMAD: A Natural, Occluded, Multi-Scale Aerial Dataset, for Emergency Response Scenarios.” WACV 2024, pages 8584–8595. Original images and annotations are CC BY 4.0. The included images are resized preview copies. [Dataset repository and official downloads](https://github.com/ArtRuss/NOMAD) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) · [Paper](https://openaccess.thecvf.com/content/WACV2024/html/Bernal_NOMAD_A_Natural_Occluded_Multi-Scale_Aerial_Dataset_for_Emergency_Response_WACV_2024_paper.html)

## WiSARD

The University of Washington publishes Visual Only, Thermal Only, and temporally synchronized Multi-Modal subsets. The official multi-modal sample is about 972 MB and the full archive is about 40.5 GB. For development, extract selected JPEG and TXT entries from the sample with an archive manager. Keep them adjacent in the original `*_VIS_*` or `*_IR_*` flight directory under `data/wisard`. The official sample and full archive indexes use those directory markers. The sample stores labels as YOLO rows `0 cx cy w h`, with normalized coordinates and class zero for a person. An empty sidecar is a labeled negative and a missing sidecar is unannotated.

The native adapter was checked on one official visible image and one official infrared image with their corresponding label files. The visible sample completed a three-strategy trial. The sample archive's two streams have different suffix sets and lack an explicit correspondence table. To use synchronized pairing with a locally verified mapping, use the manifest below and give matched frames the same `pair_id`. The application transmits each modality separately.

Credit Daniel Broyles, Christopher Hayner, and Karen Leung. “WiSARD: A Labeled Visual and Thermal Image Dataset for Wilderness Search and Rescue.” IEEE/RSJ IROS 2022. The official site publishes an MIT license notice. [Official description, sample, and license](https://sites.google.com/uw.edu/wisard/)

## AFO maritime scenario

Use the official Kaggle release or its linked Hugging Face mirror. Preserve `PART_1/PART_1/6categories/` and `6categories.names`, together with the `images/` directories inside each nested `PART_n/PART_n/`. A single part works for a reduced sample. Flattened exports with `images/` and `labels/` are also accepted. Use the original `train.txt`, `validation.txt`, or `test.txt` from part 1 for official split selection. The loader uses the original Darknet normalization and class order. It maps the release aliases `human` to `person` and `bouy` to `buoy`.

The six classes are person, wind/sup-board, boat, buoy, sailboat, and kayak. Select classes in the Sender settings or pass `--classes`. Classes absent from the installed detector require a matching maritime model. The adapter was checked on the mirror's real `a_101.jpg` and six-class label. The same image completed a three-strategy maritime trial.

Credit Jan Gąsienica-Józkowy, Mateusz Knapik, and Bogusław Cyganek. “An ensemble deep learning method with optimized weights for drone-based water rescue and surveillance.” *Integrated Computer-Aided Engineering*, 28(3), 221–235, 2021. The dataset card declares CC BY-NC-SA 3.0 IGO. Dataset redistribution, derivatives, and commercial use are subject to those terms. [Official Kaggle release](https://www.kaggle.com/datasets/jangsienicajzkowy/afo-aerial-dataset-of-floating-objects) · [Official mirror](https://huggingface.co/datasets/jgasienica/afo-dataset) · [Paper DOI](https://doi.org/10.3233/ICA-210649)

## VTSaR

The official repository describes real and synthetic aerial imagery with aligned visible and infrared examples and links to Baidu Drive. The published link target lists access code `qqru`. The Drive endpoint was inaccessible from the development environment and the repository only exposed example figures. Native archive layout, label format, and dataset license could not be verified. Retain the source dataset separately and confirm its terms before copying or publishing imagery.

Use a local manifest after acquiring and inspecting the release. Preserve the modalities as `visible` and `infrared`; record a `pair_id` only when acquisition metadata verifies a pair. The adapter validates the manifest and image paths. [Official repository and access instructions](https://github.com/zxq309/VTSaR)

## Explicit modality and pairing manifest

Create `manifest.csv` in the dataset root. Image paths are root-relative. Set `boxes` to a JSON array of XYXY records in image pixel coordinates. Leave it empty when labels are unavailable or use `[]` for a known negative. Optional visibility is preserved. The library's `pairs()` helper joins unique, equal `pair_id` values across complementary modalities within one dataset. For WiSARD use `visual` and `thermal`. For VTSaR use `visible` and `infrared`.

```csv
image,modality,boxes,pair_id
visible/frame01.jpg,visible,"[{""label"":""person"",""box"":[42,18,55,45]}]",flightA-001
infrared/frame01.png,infrared,[],flightA-001
```

The example illustrates the manifest format with invented file paths and an example annotation. Use simultaneous samples only where the source metadata confirms the correspondence.
