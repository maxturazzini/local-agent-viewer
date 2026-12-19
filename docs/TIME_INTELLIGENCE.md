# LAV-118 · Time Intelligence

## Product brief

Help a person coordinating multiple agents answer four questions. How much work ran concurrently? How quickly did agents reply, and when did people return? How concentrated are long turns? What cost can we attribute to independent agents and their children? Start with a period overview and connect observations to Day View for verification.

Max approved the plan on 19 December 2026 for development, tests and a local commit. The follow-up to LAV-116 uses the existing SQLite database. Fork history can still duplicate work and input counts (LAV-117). Do not assign productivity scores, estimate idle time, or infer savings.

The initial 90-day review found a handful of turns with more than a day of group work. Together they contributed over half of the summed duration of measurable turns in that sample. The median time to reply also varied substantially by evidence tier. Make both effects inspectable. Do not hardcode the sample or silently trim extreme values.

## Decisions and interface

- Add a lazy **Time Intelligence** tab beside Cost Intelligence. Use the existing dashboard date picker, project, user, host, source and browser time zone. Show the previous adjacent period of the same number of local dates for bounded ranges. For all time and open bounds derive missing dates from available data and omit comparison. Show actual dates and flag ongoing days. A missing baseline or zero denominator has no percentage change.
- Use dashboard typography, white cards, official AI, MAX CSS variables and existing visual patterns. Include concise keyboard and touch explanations, especially for autonomy, work, overlap and coverage. Charts must have readable values even without the Chart.js CDN. No transcript content in period responses. Respect Day View privacy settings.
- Show six period cards for human inputs, autonomy per input, agent wall-clock, agent work, parallelism and session switches. Show signed comparisons with units. Treat increases as changes without prescribing a better direction.
- Include a daily trend with a metric selector and direct navigation from a day to the same date and filters in Day View. Preserve the selected period when returning. Include agent work, wall-clock, autonomy, parallelism, human inputs, session switches and wait time. Show median and P90 for distributions, counts and shares of total duration per band and the share attributable to the slowest tenth. Users can inspect recorded observations alone and compare with or without observations exceeding 24 hours. These controls affect only the distributions and are visibly scoped.
- Show time in 0, 1, 2, 3 and 4+ active groups with human inputs, session and project switches, and switches per hour in each level. Use elapsed exposure for rates. Display measured parent and child cost, priced call coverage and a breakdown by project. Display unavailable values as such. Show loading, retry, empty and partial coverage states. Discard stale fetches.

## Semantics

Use a single read snapshot. Reconstruct once across the combined date range with the existing engine and split timelines at local midnight. Count each root group once at an instant, including the union of its descendants. Compute daily wall time by interval union and work by summing group durations. Period parallelism is summed work divided by summed wall time. Count distinct group waits before day clipping. A wait crossing midnight has portions on both days but counts once across the period. Explicit waits and days without activity remain distinct. Respect 23/25 hour days.

Assign each root turn and its confidence to its local start day once. For autonomy divide the sum of full eligible turn work by the sum of eligible inputs, including in-turn approvals, excluding interrupt markers, scheduled jobs and unresolved durations. A turn continuing after midnight can contribute more work to this cohort than to that day's calendar graph. A switch is attributed to the arriving input, comparing only within the same person, including context outside the selected filters. Use Day View's local daily sequence boundaries. Consider concurrency at input time immediately after simultaneous transitions.

For each distribution, use individual root observations, including the full elapsed duration even when it crosses a day. Use nearest-rank percentiles. Exclude open observations and report the eligible denominator and excluded count. Human cycle time measures consecutive human-initiated turns of the same session, skipping automatic restarts and internal approvals. Retain the existing technical start-to-start definition in Day View. User response time needs a visible terminal reply followed by a human request in that session. Show the limitations of historical estimates. Use duration bands below 30s, 30s–2m, 2–5m, 5–15m, 15–30m, 30–60m, 1–24h, above 24h. Include exact 24h in the penultimate band. Exact ties remain individual samples. Never average daily ratios or percentiles.

Work, lead and reply use all root starts as candidates. Return uses visible terminal replies as candidates. A background reply can qualify if the very next turn starts with a human request. Cycle uses human starts as candidates. Look for each next start even beyond the period end. A recorded cycle requires explicit evidence for both human starts. A recorded return requires evidence for both the reply and the human start. A missing second boundary is excluded. The next turn can still be open.

Attribute cost by token usage timestamp to the selected root's project, including descendants across project boundaries. Count each usage row once. Use existing effective price joins, long-context rates and cache tiers. Distinguish no usage, unpriced calls and known zero cost. Keep components without priced calls null and include known costs in a partial total. If several selected roots could own the same child, prefer a unique match to the child's project. Otherwise count it once in Shared descendants with a null project ID.

## API contract

Read-only GET /api/time-intelligence accepts the same names or IDs as enhanced /api/day plus start, end and tz in place of date and analysis. Validate dates and filters. No access on agent-only nodes. No schema migration. All durations in seconds, prices in USD, share fields as fractions from 0 to 1. Null indicates unavailable.

- Response contains tz, current, previous (null when omitted). Each period contains start, end, metrics, coverage. Current additionally contains daily, distributions, concurrency, costs.
- metrics follows Day View naming for human_inputs, autonomy_work_sec, autonomy_inputs, autonomy_sec, agent_work_sec, agent_wallclock_sec, parallelism, session_switches, project_switches, agent_waiting_for_user_sec, wait_episodes, parallel_execution_sec. coverage contains recorded, estimated, unknown. daily is a date-ordered array of {date, metrics, coverage}.
- distributions has keys work, lead, reply, return, cycle. Each contains variants all, recorded, bounded, recorded_bounded (bounded excludes durations greater than 86400s). Each variant provides {count, excluded, p50_sec, p90_sec, total_sec, top10_share, over24_count, over24_share, bands}. Each band provides {label, count, seconds, count_share, time_share}. Use the same candidate count across variants of the same metric. All variants are computed on the server without extra user requests.
- concurrency is an ordered array of {level, seconds, inputs, session_switches, project_switches} with string levels 0/1/2/3/4+. costs contains {parent_usd, child_usd, total_usd, priced_calls, calls, projects}. Project entries have the same scalar fields plus project and project_id.
- Keep the payload aggregate-only, the interface responsive and calculations deterministic. Query dates use local calendar inclusivity. Default API zone UTC. Keep /api/day and existing CLI contracts intact.

## Naming and interpretation

Use the statistical terms **50th percentile (P50)** and **90th percentile (P90)** consistently. The empirical percentile is the duration at rank `ceil(p × n)` in ascending order. For an even sample P50 picks the lower middle observation. For example, durations of 2, 4, 10 and 15 seconds give P50 of 4 seconds and P90 of 15 seconds. The longest tenth is a share of total duration, using the longest `ceil(n / 10)` observations. With fewer than ten observations, one observation determines that share.

Percentile calculation methods vary. LAV uses the inverse empirical distribution, equivalent to type 1 in [R's quantile reference](https://stat.ethz.ch/R-manual/R-devel/library/stats/html/quantile.html). The [NIST discussion of percentiles](https://www.itl.nist.gov/div898/handbook/prc/section2/prc262.htm) describes other common conventions. The [Prometheus guidance on summaries](https://prometheus.io/docs/practices/histograms/) explains why aggregated percentiles require access to the underlying observations.

The other indicators reflect LAV's measurement definitions. For example, **Autonomy per input** describes observed group work per eligible input. A higher value may reflect complexity, longer delays or different working patterns. **User response time** counts the gap between a final reply and a human request. **Agent waiting for user** requires evidence of a blocking question or decision. Both can overlap work elsewhere. **Estimated cost** uses available token prices. Show the priced fraction and keep unpriced calls visible.

Reconstructing a long interval from isolated messages can overstate work. For calendar totals, an estimated interval only contributes on dates with session evidence. Explicit execution boundaries can span silent days. Full observations remain available for distribution analysis, with a separate control for durations over 24 hours. Display the distinction in help text.

## Acceptance checks

1. A turn from 23:55 to 00:05 with an approval wait 23:58–00:01 contributes 180 and 240 work seconds. Across both days there is one turn and one 180s wait. Autonomy at launch is 420s / 2 inputs = 210s.
2. Human starts at 09:00 and 09:30 separated by an automatic 09:10 restart yield one 1800s human cycle. The existing technical intervals remain 600s and 1200s.
3. Exercise DST, empty dates, previous zero, no prices and partial prices, parent and child overlap, simultaneous boundaries, source filters, multiple users, unknown duration, long tails, duration bands and weighted ratios.
4. Verify 7/30/90 days against independent aggregates. Verify responsive layout, privacy, tooltip access, distribution toggles, keyboard access, drill-down, errors and empty results. Keep the 90-day check read-only and free of private transcript excerpts.
