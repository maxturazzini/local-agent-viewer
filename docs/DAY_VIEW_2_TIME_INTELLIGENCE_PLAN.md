# LAV-116 · Day View 2.0

Day View 2.0 follows LAV-55. It answers what the agents were doing on a selected local day, which runs overlapped, and when a person needed to intervene. The timeline links back to the underlying session or message so users can verify a marked event.

## Milestones

1. Capture the lifecycle signals available in Claude Code and Codex logs. Persist only event types, timestamps, identifiers and durations in `session_events`. Keep event writes idempotent and sync events with sessions through the existing export and ingest paths. Older collectors and agents must be able to exchange sessions without event data.
2. Derive activity from lifecycle events and transcript evidence. Apply the project, user, host and source filters and clip intervals to the selected local day. Carry the strength of the evidence through to the response and chart.
3. Expose activity through `GET /api/day?date=YYYY-MM-DD&analysis=activity&tz=Europe/Rome` and `lav day YYYY-MM-DD --analysis activity --tz Europe/Rome`. Activity defaults to UTC when the time zone is omitted. Preserve the existing Day View bundle and its UTC semantics for callers that omit `analysis`.
4. Add Activity, Waiting, Parallelism and Classic views to the dashboard. Show when people sent input, where agents ran concurrently and which sessions paused or stopped. Provide zoom and keyboard-accessible detail and transcript links. A link includes both the session and project identifiers, plus the local message ID when available.
5. Verify the analysis and browser behavior on a synthetic fixture and a read-only sample of recent sessions. Include a mixed-version sync check before deploying to the collector.

## Day and evidence model

Use the half-open interval from local midnight to the next local midnight, expressed as UTC bounds. Days can span 23, 24 or 25 hours. Attribute point events to their day and intersect each interval with the selected bounds. Group events and transcript messages by `(session_id, project_id)`, and resolve human switches within each user's own input sequence.

| Coverage | Definition |
|---|---|
| Recorded | Lifecycle events supply the timing evidence for the interval. Use logged starts, terminal events and explicit waits where available. |
| Estimated | Transcript evidence bounds a plausible period of work where lifecycle telemetry is incomplete. Keep inferred intervals visibly marked. |
| Unknown | Evidence is too sparse to establish duration or state. Keep gaps visible and retain known point events, such as a lone prompt. |

Build state intervals for agent activity and explicit waits, with point events for human inputs, completions and interruptions. User-role context injected by a harness, developer instructions, tool results and subagent notifications do not count as human prompts. Show the start and end of recorded waits where available and preserve unresolved waits or other open boundaries as incomplete evidence. A recorded completion describes a turn stopping with a completion signal. The transcript provides the context for judging the result.

## Metrics

| Metric | Definition |
|---|---|
| Human inputs | Count of genuine human input events in the selected day. |
| Agent lead time | Request to the last associated completion, including descendants. The terminal response remains a separate timestamp. |
| Autonomy per input | Sum execution for eligible groups launched that day, excluding explicit waits. Divide by the number of initiating and in-turn human inputs. |
| Agent work | Sum of active seconds across root groups. Overlapping descendants count once within the same group. |
| Return time | Terminal answer to the next human request in the same conversation. Leave this empty for a conversation with no follow-up. |
| Cycle time | Elapsed time between consecutive human requests in the same conversation. |
| Agent wall time | Duration of the union of active intervals. An overlapping second contributes once. |
| Parallelism | Agent work divided by agent wall time when there is measured or estimated active time. |
| Active concurrency | Number of distinct active sessions over time. Include the peak, its timestamp and accumulated time at each concurrency level. |
| Session and project switches | Changes in session or project between consecutive human inputs from the same user. |
| Interruptions and completions | Counts of observed abort and completion events in the selected local day. |
| Subagent work | Active seconds attributable to child sessions within the filtered view. |

Keep the legacy keys, including `rows`, `concurrency` and `worktime`, in the activity response. The `analysis` object provides the local-day bounds, time zone, metric values, coverage, intervention evidence and activity concurrency. Dashboard states and markers use labels, shapes or patterns alongside color.

## Interaction design

Give the timeline priority below six indicators for inputs, autonomy per input, agent wall-clock, agent work, parallelism and switches. Keep technical counts, historical heuristics, measurements by concurrency level and coverage expandable. Preserve the last selected mode locally.

- **Activity** overlays execution, explicit waits and response-to-return bands on continuous project-colored session spans. Keep a separate lane for human input and collapse crowded markers into expandable counts.
- **Waiting** distinguishes execution with and without other same-user interventions. Use hollow markers outside the visible filters and let the user expand the context explicitly. Avoid assigning personal idle time, hours saved or productivity scores.
- **Parallelism** distinguishes one, two, three and four or more executing groups. Allow separate curves for group execution, subagents, open spans and explicit blocks.
- **End-to-end** retains continuous project bars. Synchronize cursor and zoom with the concurrency chart. Provide keyboard and touch access to each interval's timing, measurement quality and source interaction.

## Validation

| Scenario | Expected check |
|---|---|
| Two runs overlap from 09:05 to 09:10, with A active 09:00–09:10 and B active 09:05–09:15 | 1,200 agent seconds, 900 wall seconds, peak 2, 600 seconds at concurrency 1 and 300 at concurrency 2. |
| Explicit wait, interruption and completion in one fixture | Waiting time is excluded from active work. End markers use the appropriate event type. A permission or clarification tool call alone supplies no completion evidence. |
| Empty day, lone prompt, missing terminal signal and transcript-only import | Cover empty and partial evidence. A lone prompt remains visible without an assigned work duration. |
| A run crosses local midnight, including a Europe/Rome DST transition | The run is split at local midnight. Spring-forward and fall-back show actual elapsed intervals and use the correct UTC query bounds. |
| One session ID appears under two projects, with multiple users, hosts and sources | Filters scope all metrics and rows consistently. The intervention link opens the exact project and focuses the intended message, including in compact mode. |
| Legacy API and CLI, agent role and mixed-version sync | Legacy outputs retain their structure, the agent role continues to gate dashboard endpoints, and replaying events does not duplicate them. |
| Recent Claude Code and Codex sessions, a long-lived session and a day with parallel subagents | Compare a sample of event markers and durations to the underlying logs, then inspect the timeline at normal and zoomed scales. Include a transcript-only source to verify the estimated and unknown coverage display. |

## Later Time Intelligence work

Use the settled Day View definitions to build multi-day trends and distributions. Compute P50 and P90 from individual eligible observations and report the sample size and coverage. Compare session and project switch frequency with time at different concurrency levels, with filters for user, project, host and source. Add an attributable cost breakdown with parent and child work and its associated pricing coverage.

## References

- Anthropic measures elapsed autonomous agent work and tracks interventions as observable signals. [Measuring AI agent autonomy in practice](https://www.anthropic.com/research/measuring-agent-autonomy)
- ParallelPilot studies supervision of concurrent coding agents and the value of connecting the overview to implementation evidence. [ParallelPilot: Supporting Coordination and Monitoring in Parallel AI Coding](https://arxiv.org/abs/2609.33113)
- Grafana's state timeline illustrates timestamped intervals and visible gaps when data is missing. [Grafana state timeline](https://grafana.com/docs/grafana/latest/visualizations/panels-visualizations/visualizations/state-timeline/)
- WCAG calls for visual cues beyond color when conveying meaning or actions. [W3C Understanding SC 1.4.1, Use of Color](https://www.w3.org/WAI/WCAG22/Understanding/use-of-color)
