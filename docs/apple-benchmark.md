# Apple: the skill against a professor's hand-built model


| Item | Professor (2025) | Skill v1.8 run a / b (Dec 2026) | Kind of difference |
|---|---|---|---|
| Price at the time | 192.34 | 345.87 | data date |
| Value (base, 12-month) | 108.55 (bull 126.00, bear 93.24); file is saved on Bear: 86.93 today / 93.24 in 12 months | 95.91 / 109.96 today | |
| Value / price | about 0.56x base (0.45x as saved) | 0.28x / 0.32x | mostly the price, up 80% |
| Rating | DO NOT BUY | DO NOT BUY | same |
| Cost of equity | 13.28% | 12.55% / 12.35% | close |
| Risk-free rate | 4.33% | 5.01% | data date |
| Equity risk premium | 6.5% historical | 6.5% historical (v1.9: 4.62% implied) | v1.9 departs |
| Betas: forward / comparable / historical | 1.38 / 1.05 / 1.29 | 0.34-0.42 / 1.19-1.25 / 1.07 | inputs |
| Ke weights | forward 100%, others 0 | forward 0, others 50/50 (v1.9: historical leads 60/30/10) | method |
| Company EPS growth (5-yr) | 14.5% | 10% / 8% | input |
| S&P 500 EPS growth (5-yr) | 9.32% (CapIQ / Bloomberg) | 21.9% / 13.0% | input, unstable in the skill |
| Forecast years | 5 (FY2025-2029) | 6 | small |
| Fade stage | none | none | same |
| Terminal growth | 4.0% (grid 3.25-4.75%) | 2.5% (rule: 2-3%) | method |
| Terminal value | final FCFE x (1+g) / (Ke - g) | net income x (1+g) x (1 - g / ROE) / (Ke - g) | method |
| Revenue | products: iPhone units x price, Mac, iPad, Wearables; Services growth | run a: 5 regions with margins; run b: iPhone, Services, product and service gross margin | run b is closer |
| Cross-checks | FCFF at WACC 13.0% (82.68), P/S, P/E, PEG ranges | reverse DCF | |

Reading: the professor's model and the skill are the same family (the Ke sheet is the same template) and reach the same
conclusion, a value far below the price with a cost of equity near 13% on a 6.5% historical premium. The skill's low
value/price ratio on AAPL is therefore mostly the share price (192 -> 346), not a method fault.
Where they differ in method: terminal growth 4% vs 2.5%, the plain terminal formula, and which beta carries the weight.
The forward beta moved from 1.38 (professor) to 0.34-0.42 (skill) only because of the two growth inputs.

The professor's model was built in spring 2025 and is used here as a reference with her permission. Her workbook
is not part of this repository. The skill runs shown are from v1.8 (December 2026); later versions adopted her
driver-based revenue build (products before regions, volume x price) and show the value at both the historical
and today's implied premium.
