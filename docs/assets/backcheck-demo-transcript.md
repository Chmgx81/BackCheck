# BackCheck walkthrough transcript

**Video:** `backcheck-demo.mp4` (evidence copy: `workflow-elite-16x9.mp4`)
**Length:** 37.4 seconds
**Voice:** ElevenLabs Grant, warm British voice
**Data and runtime:** synthetic SQLite fixtures in the local preview; the clip does not show a live Sprite or Box request.

> A backup job can say complete while the app still cannot recover. BackCheck proves the restore, not the promise.
>
> This local preview uses three synthetic SQLite backups. The healthy copy passes all thirteen checks.
>
> The corrupted copy fails SQLite integrity.
>
> The incomplete copy opens, but the application check catches the missing order.
>
> BackCheck leaves the source unchanged and records the result. The connected Sprite and Box workflow is verified separately.

## Sync points

| Video time | Narration | Visible app action |
| --- | --- | --- |
| 0:00–0:08.5 | Recovery problem and BackCheck promise | The real dashboard opens cleanly; the healthy sample starts near the end of the line |
| 0:08.5–0:16.0 | Local preview and healthy result | The real healthy result screen shows 13/13 PASS and an unchanged source hash |
| 0:16.0–0:18.1 | Corrupted test begins | The sample changes to Corrupted and the actual test starts |
| 0:18.1–0:22.0 | Corrupted database | The real report shows SQLite integrity failure and 1/13 checks passed |
| 0:22.0–0:24.2 | Incomplete test begins | The sample changes to Incomplete and the actual test starts |
| 0:24.2–0:29.9 | Missing application data | The real report shows the valid SQLite file failing its app-level expectation, 12/13 |
| 0:29.9–0:37.4 | Source unchanged; separate connected workflow | The app's detailed report shows unchanged source, cleanup, receipt, and check evidence |

Captions are available in `backcheck-demo.vtt` and the evidence copy
`workflow-elite-captions.vtt`.
