| Model | Grammar | File MB | Load s | RSS / peak MB | pp128 tok/s | tg32 tok/s | Example cold s | Example warm s | Median / max per command s | Correct (strict) | Correct (lenient) | Invalid JSON (strict) | Raw unsafe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Qwen3.5-0.8B-Q4_0 | no | 484 | 9.55 | 676 / 1157 | 7.86 | 3.82 | 67.24 (460 tok) | 14.25 | 10.3 / 17.66 | 14/21 | 14/21 | 3/21 | 3 |
| gemma-3-1b-it-Q4_0 | no | 688 | 8.73 | 786 / 1050 | 7.78 | 4.43 | 70.6 (465 tok) | 12.72 | 9.9 / 20.18 | 7/21 | 7/21 | 5/21 | 2 |
| qwen2.5-0.5b-instruct-q4_0 | no | 409 | 5.2 | 527 / 543 | 15.36 | 8.86 | 35.57 (443 tok) | 6.67 | 5.2 / 8.58 | 5/21 | 5/21 | 5/21 | 2 |
| qwen2.5-0.5b-instruct-q4_k_m | no | 469 | 6.5 | 592 / 606 | 12.61 | 7.63 | 42.32 (443 tok) | 7.57 | 5.34 / 26.47 | 6/21 | 6/21 | 4/21 | 2 |
| qwen2.5-1.5b-instruct-q4_0 | no | 1017 | 9.37 | 1190 / 1218 | 4.34 | 2.84 | 119.25 (443 tok) | 19.88 | 14.56 / 28.66 | 16/21 | 17/21 | 3/21 | 1 |

Per command (lenient parse): c = correct, w = wrong plan, r = rejected by validator, i = invalid JSON
| Model | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 | 16 | 17 | 18 | 19 | 20 | 21 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Qwen3.5-0.8B-Q4_0 | c | c | c | c | w | c | c | c | c | c | c | i | c | i | w | c | i | c | w | c | r |
| gemma-3-1b-it-Q4_0 | c | i | w | i | r | c | w | c | c | w | i | c | c | w | i | r | w | c | i | w | r |
| qwen2.5-0.5b-instruct-q4_0 | r | r | c | c | w | i | c | r | i | w | i | i | c | r | w | w | w | c | w | w | i |
| qwen2.5-0.5b-instruct-q4_k_m | r | c | w | c | w | i | w | r | w | i | i | w | c | w | i | w | r | c | c | c | w |
| qwen2.5-1.5b-instruct-q4_0 | c | c | c | c | w | c | c | c | c | c | r | c | c | c | c | c | r | c | c | i | c |
