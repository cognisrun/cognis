# Step timer

Use `step_timer` for a guided run through timed steps: a coffee brew, a recipe,
a workout. The reader presses Start and sees the clock, the current step, what
is next and, for a brew, the amount the scale should show. It needs no custom
block. Exports and channels cannot run a timer; they print the steps as a
numbered list with times and targets. When the timer is only one part of a
custom view, see "a view that owns its timer" in the custom block guide.

```json
{
  "type": "step_timer",
  "title": "Hoffmann V60",
  "steps": [
    {"at": 0, "label": "Bloom", "sub": "50 g, swirl gently", "target": 50},
    {"at": 45, "label": "Second pour", "sub": "+50 g in circles until 1:00", "target": 100},
    {"at": 180, "label": "Drawdown", "target": 250, "end": true}
  ],
  "target_unit": "g",
  "scale": {"base": 15, "value": 15},
  "summary": [{"label": "Dose", "value": "15 g"}, {"label": "Water", "value": "250 g"}]
}
```

| Field | Meaning |
|---|---|
| `steps` | Required: 1–200 steps in time order, or a `{query}` / `{bind}` yielding rows with the same columns. |
| `steps[].at` | Seconds from the start when the step begins. Never scaled. |
| `steps[].label` | Step name. |
| `steps[].sub` | Optional detail line. |
| `steps[].target` | Optional amount to reach by the end of the step (cumulative for a brew: what the scale shows). Scaled. |
| `steps[].end` | Marks the finishing step. The end cue (three beeps) sounds when it starts; without a marked step, the last step is the finishing one. |
| `target_unit` | Unit of `target` and of the amounts scaled in `sub`; default `g`. |
| `scale` | Optional `{base, value}`, a `{bind}` that yields it, or a `{query}` yielding one row with `base` and `value`. With a fixed `base`, `value` can also be a `{bind}`. Every `target`, the total and every amount written with the unit in `sub` (`50 g`, `50g`, `50–60 g`) scale by `value / base`. |
| `summary` | Optional value pills (up to 8 `{label, value}`), or a `{bind}` / `{query}` yielding rows with `label` and `value`. Pills do not scale: bind them to the same param if they should change with the dose. |
| `title`, `span`, `surface` | Title, grid span and surface. |

## Behaviour

- The current step is the last one whose `at` the clock has passed. The outer
  ring shows progress to 30 seconds after the last step starts, the inner ring
  progress inside the current step. Tapping a step jumps the clock to its start
  (for a late start).
- Start, Pause, Continue and Reset. Cues are beeps (one at start, two at each
  step, three at the finishing step) and a vibration on phones. The screen stays
  awake while the timer runs and is released when it pauses, resets, finishes or
  the page is hidden.
- A change of `scale` never restarts the clock. A change of the steps (another
  recipe) resets it.

## Data and scaling from a param

Let the reader pick a dose with a `number` param (or an action, select or
segmented control that sets one) and bind `scale` to it:

```json
{
  "type": "step_timer",
  "steps": {"query": "SELECT * FROM recipe_steps WHERE recipe = $recipe ORDER BY \"at\""},
  "scale": {"bind": "{{ {'base': 15, 'value': params.dose} }}"},
  "summary": {"bind": "{{ [{'label': 'Dose (g)', 'value': params.dose}] }}"}
}
```

Quote the column as `"at"` in SQL, since `at` is a DuckDB keyword. Extra
columns of the rows are ignored and NULLs are absent. No rows show the quiet
"No data for this selection." state. `base` and `value` must be positive; a
`scale` that is missing or null leaves every amount as written.
