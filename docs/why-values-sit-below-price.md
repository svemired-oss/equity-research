# Why the skill values most companies below the market price

Fourteen live runs on v1.12 (December 8, 2026), two per company. No input was tuned to reach a price. Figures are from the checker reports of those runs.

| Company | Price | Skill value (a / b) | Value / price | Cost of equity used | Analysts use | Value at today's premium | Cost of equity the price needs | Price / next-year EPS |
|---|---|---|---|---|---|---|---|---|
| KO | 94.85 | 75.65 / 83.61 | 0.80-0.88 | 6.9-7.1% | 6.8-8.3% | 86.93 / 98.93 | 6.0-6.6% | 28-29x |
| UPS | 116.07 | 93.55 / 88.61 | 0.76-0.81 | 11.4-11.5% | 7.5-9.5% | 121.54 / 114.72 | 9.3-9.7% | 17-22x |
| CRM | 180.21 | 138.03 / 108.67 | 0.60-0.77 | 13.2% | not listed | 173.60 / 136.86 | 8.7-10.5% | n/a |
| AMZN | 255.26 | 139.49 / 128.74 | 0.50-0.55 | 12.2-12.3% | 6.3-9.4% | 191.88 / 173.94 | 7.8-8.3% | n/a |
| CAT | 596.11 | 256.17 / 255.32 | 0.43 | 13.1-13.6% | 7.4-14% | 335.69 / 339.89 | 7.2-7.6% | n/a |
| COST | 1,095.26 | 378.64 / 353.83 | 0.32-0.35 | 8.7-9.3% | 8.2-8.8% | 471.10 / 456.23 | 4.7-5.1% | 49x |
| AAPL | 349.46 | 109.95 / 120.27 | 0.31-0.34 | 12.0% | 8.5-13.3% | 145.77 / 160.04 | 5.8-6.1% | 36-37x |

## What explains the gap

1. **The 6.5% historical market premium (the method of the reference models, kept as the main value by choice).** With a 5.0%
   risk-free rate it puts the market's own return at 11.5%. The cost of equity comes out 2 to 4 points above what
   analysts publish for AAPL, AMZN, UPS and CAT. At today's implied premium (4.62%) the same cash flows are worth
   15 to 38% more, and KO and UPS land on the market price (0.92-1.05x), CRM close to it (0.76-0.96x).
2. **High betas on top of that premium.** CAT's own beta gives 15.8% and AMZN's 14.5%; with a 6.5% premium every 0.1
   of beta adds 0.65 points.
3. **Market multiples no cash-flow model reaches.** Costco trades at 49 times next year's earnings and Apple at 36
   times while their earnings grow 8-10% a year. To justify the price the model would need a cost of equity of
   4.7-6.1% (at or below the 5.0% Treasury yield) or growth of 7-10% forever. Even at today's premium the skill
   values them at 0.42-0.46x. This part is the market, not the model.
4. **Forecast shape, a smaller effect.** Five or six forecast years, then 2.5-3% growth forever. For companies still
   growing 10%+ (AMZN, CRM) the years after 2031 are cut to 3% at once. The terminal formula itself is not the
   cause: the plain formula gives a value 1-7% higher for AAPL, KO, UPS and CAT, 10-23% higher for AMZN and
   16-19% higher for CRM, and 12-13% lower for COST.
5. **Not a cause:** revenue growth and margins are in line with consensus-type figures in the runs (AAPL services
   +9-11%, AMZN margin rising to 17%), and reinvestment at the terminal year is modest for high-return companies.

## Reading

The skill is conservative by construction in one place, the 6.5% premium, and that is a method choice already made
(show both). The rest of the gap for AAPL, COST and CAT is price, not error. A DO NOT BUY on all seven is the
result of the main line using 6.5%; on the today's-premium line KO, UPS and CRM (run a) are close to fairly priced.

## What was done about it

From v1.14 the Cover shows the value and the 12-month target at both premiums as a range, and the rating reads
the range: **BUY** when the stock clears the cost of equity at both ends, **DO NOT BUY** when it clears neither,
and **BUY ONLY AT TODAY'S PREMIUM** when it clears only at the lower cost of equity. The inputs were not changed
to move any value toward its price. Version 2.5 returned to the two-label rule of the hand-built models: the
rating reads the cost of equity the model uses, and the figures at today's premium are shown for information.
