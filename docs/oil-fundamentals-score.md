# Oil Fundamentals Score

The Model dashboard shows inventory tightness and independent oil readings. Inventory keeps the original five-year seasonal percentiles and 50/25/25 crude, gasoline and distillate weights. Its historical component impacts reconcile to the inventory score minus 50. Other readings show their own signed distance from 50, with no cross-component weights or overall score.

## Methodology and evidence

| Reading | Calculation | Historical evidence |
| --- | --- | --- |
| Inventory tightness | Inverse five-year seasonal stock ranks. Available weights rescale at 75% coverage. | Original WPSR editions |
| Production and consumption | Separate four-week changes versus the preceding four weeks, ranked against the previous three years of changes. Lower U.S. crude production or higher U.S. total products supplied raises the respective reading. Products supplied is an apparent-consumption proxy. | Original WPSR balance sheets |
| Refinery activity | Same trend rank for U.S. crude inputs. Higher throughput raises the reading for refinery demand for crude. | Original WPSR balance sheets |
| Physical flows | Same trend rank for net U.S. crude exports. Both legs must cover the same week and, for the archive, the same edition. Higher net exports reduce domestic availability. | Original WPSR balance sheets |
| Supply–demand balance | Day-weighted mean of global liquids supply minus consumption for the next three forecast months. Zero maps to 50, a 2 mb/d deficit to 100 and a 2 mb/d surplus to 0. | Checksum-verified STEO workbooks with a single retained source revision |
| STEO revisions | Change in that balance over the identical three forecast months and definitions versus the preceding monthly edition. Zero maps to 50 and ±1 mb/d spans the scale. | Same verified workbooks, with forecast status in both editions |
| Futures curve | Direct settlements for the first two consecutive listed WTI months. Flat maps to 50, +$2/bbl backwardation to 100 and −$2/bbl contango to 0. | Checksum-verified pricing publication with retained CL capture times and contract identifiers |
| CFTC positioning | Three-year rolling rank of disaggregated WTI futures-only managed-money net as a share of open interest. Higher means more long exposure. | Verified local catalog captures starting at first recorded availability. The chart uses capture days. |

Every weekly trend requires eight consecutive observations and at least 52 eligible prior changes. Positioning requires at least 52 prior reports. Edition dates without release times become eligible the next New York calendar day. The score uses the shared STEO workbook availability cutoff, including EIA publication discrepancies and workbook corrections. A published EIA API snapshot may update current weekly readings while original editions are pending or their comparison window is incomplete. The chart retains only verified editions. [WPSR archive](https://www.eia.gov/petroleum/supply/weekly/archive/), [December 2026 STEO](https://www.eia.gov/outlooks/steo/outlook.php)

## Comparison with Fundamental Lab

Fundamental Lab CL Score v3 combines physical tightness, positioning, momentum and volatility with 40/20/25/15 weights. Its physical subscore uses seasonal inventory gaps, 13-week flow trends and a conditional STEO allocation. It gives Cushing and component products zero weight where they overlap national aggregates. Its signed contributions and minimum coverage checks are useful precedents.

Research already has family-based voting and source provenance in Oil Market Assessment, same-period comparisons in its STEO assessment, actual listed spreads in Market Structure, and net/OI calculations in its positioning evidence. The score reuses those inputs and calculations. The Lab's gross imports and exports become one net flow. Refinery inputs represent runs without a second utilization vote. Managed-money net/OI represents positioning without additional votes for the same net position across lookbacks. The STEO level and change describe the same forecast balance, so they remain individual readings. The futures spread and positioning sit outside physical and forecast fundamentals. Neither price momentum nor a forecasted oil price contributes a score.

The feature pipeline's historical as-of gate remains in force. Live API observations, dated publisher editions, and locally captured revisions have different availability evidence. Monthly feature summaries and current-vintage annual files cannot reproduce original release history by assigning a typical publication lag. This dashboard makes descriptive comparisons within each source's verified coverage.

## Retained WPSR backfill

The existing recent WPSR collector imports new editions. To extend physical history from previously downloaded tables, run the archive importer with `--start <date> --apply --retained-tables-only`. It checks the current publisher index and retained receipts for each edition.
