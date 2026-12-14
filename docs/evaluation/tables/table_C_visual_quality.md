### Table C — Visual quality and detection at equal transmitted bytes (content pass: every VisDrone2019-DET-val frame with ≥1 person)

Constrained link regime (Moderate and Poor presets produce identical content). Low-quality, downscaled and progressive JPEG were each encoded to the transmitted byte count of Fixed ROI for the same frame. Detections are those of the receiver on the actual reconstructed image.

| Method                           |   Frames | PSNR (dB)    | SSIM          | ROI-PSNR (dB)   | Transmitted bytes (KB)   |   Recall@0.25 |   mAP@0.5 |   Frames recognised (%) |
|:---------------------------------|---------:|:-------------|:--------------|:----------------|:-------------------------|--------------:|----------:|------------------------:|
| Original (reference)             |      531 | —            | —             | —               | —                        |         0.075 |     0.094 |                    28.8 |
| Full Image                       |      531 | 39.09 ± 2.49 | 0.975 ± 0.010 | 35.41 ± 2.16    | 136.2 ± 30.8             |         0.074 |     0.093 |                    29   |
| Fixed ROI                        |      531 | 27.95 ± 3.48 | 0.798 ± 0.083 | 27.84 ± 5.90    | 50.1 ± 30.7              |         0.074 |     0.093 |                    29.4 |
| Low-quality JPEG                 |      531 | 31.45 ± 5.44 | 0.870 ± 0.094 | 27.50 ± 5.23    | 50.1 ± 30.6              |         0.069 |     0.085 |                    25.4 |
| Downscaled JPEG                  |      531 | 30.27 ± 4.75 | 0.854 ± 0.103 | 25.79 ± 4.67    | 49.5 ± 29.4              |         0.069 |     0.086 |                    25   |
| Progressive JPEG                 |      531 | 31.52 ± 5.78 | 0.868 ± 0.099 | 27.57 ± 5.53    | 50.1 ± 30.6              |         0.069 |     0.085 |                    25.4 |
| Fixed ROI (sufficient bandwidth) |      531 | 39.09 ± 2.49 | 0.975 ± 0.010 | 35.41 ± 2.16    | 156.7 ± 32.1             |         0.074 |     0.093 |                    29   |
