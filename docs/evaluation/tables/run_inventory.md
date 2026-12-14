| Phase          | Design                                                          |   Trials recorded |   Succeeded |   Failed |   Distinct frames |   Runs |
|:---------------|:----------------------------------------------------------------|------------------:|------------:|---------:|------------------:|-------:|
| main           | 20 frames × 5 runs × 3 presets × 6 methods                      |              1800 |        1800 |        0 |                20 |      5 |
| v1             | 8 frames × 3 runs × 3 presets × 3 methods                       |               216 |         216 |        0 |                 8 |      3 |
| sweep          | 8 frames × 3 runs × 7 rates × 3 methods                         |               504 |         504 |        0 |                 8 |      3 |
| timevar        | 8 frames × 3 runs × 5 profiles × 3 methods                      |               360 |         360 |        0 |                 8 |      3 |
| ablation       | 8 frames × 3 runs × 28 configuration/method pairs               |               672 |         672 |        0 |                 8 |      3 |
| v1_as_reported | 8 frames × 1 run × 3 presets × 3 methods (in-process v1 shaper) |                72 |          72 |        0 |                 8 |      1 |
| content_pass   | every VisDrone2019-DET-val frame, deterministic methods, 1 run  |               548 |         548 |        0 |               548 |      1 |
