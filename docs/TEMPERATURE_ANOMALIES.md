# Temperature anomaly detection and reporting

A tank sensor reads **55 → 61 → 61 → 55 °C** while the display stays at **55 °C**. Did the
filter catch a spike? How many readings did it reject? The answer depends on the smoothing mode.

This guide covers pyezgeyser 0.4.0 and ezGeyser Direct 0.10.2. An **incident** is one disturbance
in one sensor's readings. A **sample** is one reading. Several samples can belong to one incident.

## What the same spike looks like in each mode

Assume the sensor has been steady at 55 °C for 30 seconds and reports once per second. The two
61 °C samples arrive one second apart. The next sample is back at 55 °C.

| Mode | What the display shows | Incidents | Rejected samples | Why |
|---|---|---:|---:|---|
| Off | 55 → 61 → 61 → 55 °C | 1 | 0 | Each valid reading goes straight to the display. |
| Standard | 55 °C throughout | 1 | 0 | Two high readings leave the middle value of the last five at 55 °C. |
| Enhanced | 55 °C throughout | 1 | 2 | The temperature returned before five high readings confirmed a change. |
| Aggressive | 55 °C throughout | 1 | 2 | The temperature returned before eight high readings confirmed a change. |

All four modes record a **6 °C swing**. Only the explicit outlier check increments the rejected
sample count. A smooth graph and zero rejected samples can therefore accompany a large spike.
[How the smoothing algorithms work](TEMPERATURE_SMOOTHING.md)

## Where to find the report in Home Assistant

Open the geyser's device page and look under **Diagnostics**. Each probe has its own entity.
The examples below use a geyser named Kitchen.

| Entity | Example ID |
|---|---|
| Temperature top variation | `sensor.kitchen_temperature_top_variation` |
| Temperature bottom variation | `sensor.kitchen_temperature_bottom_variation` |

The entity's value is the **largest qualifying swing in the last 24 hours**. A value of zero means
there is no qualifying swing. Check the incident counts for smaller rejections or dropouts.
Monitoring works even when the separate raw temperature entities are disabled.

Open the entity's attributes to find `top_1`, `top_2` and `top_3`. Only occupied ranks appear.
The following example shows three separate incidents on the bottom sensor, sorted by range.
Times are illustrative. Each sequence begins with the reading just before the disturbance.

| Rank | Local time | Significant readings (°C) | Range | Time between extremes |
|---|---|---|---:|---:|
| `top_1` | 14:32:05 | 33.0 → 26.2 → 33.1 | 6.9 °C | 1 s |
| `top_2` | 09:15:22 | 44.8 → 50.2 → 45.1 | 5.4 °C | 1 s |
| `top_3` | 18:40:11 | 33.0 → 29.0 → 30.8 | 4.0 °C | 1 s |

The entity reads **6.9 °C**. The third incident shows why the monitor keeps the extremes.
The first and latest readings are only 2.2 °C apart, but the sensor fell by 4.0 °C before
partially recovering. Its **variation** is 4.0 °C and its **signed deviation** is −4.0 °C.

### How the ranking works

1. For an open incident, compare its valid readings within a rolling **60-second** window.
   Include the preceding reading when available. The window can cross a clock-minute boundary.
2. Subtract the minimum from the maximum. Keep the largest range seen for that incident.
   Overlapping windows can update an entry, so a single disturbance occupies at most one place.
3. Rank incidents with a range of **at least 2 °C**. Larger swings come first. The more recent
   incident wins a tie. The top and bottom sensors have separate rankings.
4. Keep each summary for **24 hours after its last update**, normally the time the incident ended.
   When an entry expires, the next eligible incident moves up. A fourth incident can enter the top
   three even if the temperature has stayed steady since.

The 60-second window limits how far apart the two extremes can be. The 24-hour period determines
which incidents are available for the report. A gradual rise of 3 °C over a minute, by itself,
does not trigger the abrupt-change check.

## What opens an incident?

The monitor uses the device's readings before smoothing. For a sudden change, the **baseline** is
the preceding recent valid reading. During the incident, the monitor keeps comparing against that
starting value. The defaults below apply to both probes.

| Flag | Trigger | Example |
|---|---|---|
| `spike` | A rise of at least 2 °C or an upward jump held by the outlier filter | 55 → 61 °C |
| `dip` | A fall of at least 2 °C or a downward jump held by the outlier filter | 33 → 29 °C |
| `dropout` | The device reports that the sensor is invalid | 55 °C → unknown → unknown |
| `excessive_noise` | The estimated spread around the local trend reaches 0.5 °C for at least 5 seconds | Repeated fluctuations around a steady temperature |

**A smaller jump can still count.** After a steady 55 °C, Aggressive can hold a reading of 56.7 °C.
If the next reading is 55 °C, the report gains one incident and one rejected sample. Its 1.7 °C range
falls below the 2 °C ranking threshold.

**One incident can have several flags.** Suppose the device reports 55 °C, then a fault, then 61 °C,
then 55 °C at one-second intervals. The monitor can use the earlier baseline because the first valid
reading after the fault arrives within 3 seconds of the last valid reading. This gives one incident
with both `dropout` and `spike`. After a longer fault the monitor discards the old baseline.
A failed network request supplies no sample. An invalid reading contributes no numeric temperature.

### How noise is measured

The monitor looks at up to 30 seconds of recent valid readings. It needs at least 10 samples spanning
at least 9 seconds. It estimates the heating or cooling trend from the middle temperatures and times
of the first and second halves of the window, then subtracts that trend.

The remaining differences show how much the readings wobble around the trend. The monitor takes
their median absolute deviation (MAD) and multiplies it by 1.4826. A sudden step of 2 °C or more
restarts this noise calculation. The 0.5 °C and 5-second settings are initial software defaults.
A noise flag describes the observed variation. Establishing an electrical cause requires additional evidence.

### How an incident ends

Once the filter has finished deciding and the noise condition has cleared, the monitor checks for
recovery or a sustained change.

- **Recovered** means the reading came back within 1 °C of the baseline, the filter discarded the
  excursion, or the probe recovered without a usable baseline.
- **Sustained** means the reading was still displaced at least 10 seconds after detection.
- **Interrupted** means the monitor reset, time moved backwards, or the next observation came after
  a gap of more than 30 seconds. Restoring an unfinished incident also closes it as interrupted.

A new disturbance after recovery gets its own ID, even in the same minute.

## Reading the attributes

| Summary attribute | How to read it |
|---|---|
| `total_incidents` | Number of distinct incidents for this probe, including active incidents. |
| `spikes`, `dips`, `dropouts`, `excessive_noise` | Incidents carrying each flag. Their sum can exceed the total. |
| `rejected_samples` | Individual samples discarded by the outlier filter. Pending samples can still be accepted. |
| `last_incident` | Local start time of the newest incident, including incidents outside the top three. |
| `window_seconds`, `retention_hours` | Measurement window and history period, normally 60 seconds and 24 hours. |

Each ranked entry contains the following details. Temperatures and differences use the entity's
temperature unit. For example, a swing of 5 °C equals a swing of 9 °F.

| Fields inside `top_1`, `top_2` or `top_3` | Meaning |
|---|---|
| `time`, `duration_seconds`, `samples` | Detection time, elapsed time and affected sample count. The recovery sample is excluded from the count. |
| `flags`, `resolution` | Observations and how the incident ended. The resolution is empty while it is open. |
| `baseline`, `ending`, `sequence` | Starting reference, latest reading and a compact sequence of significant points from the largest swing. Repeated values collapse. |
| `minimum`, `maximum`, `variation`, `deviation` | Extremes, their difference and the largest signed departure from the baseline. |
| `minimum_at`, `maximum_at`, `seconds_between_extremes` | Local times of the extremes and the elapsed time between them in either direction. |
| `filter_mode`, `decision`, `rejected_samples` | Active preset, outlier decision and discarded sample count for this incident. |
| `display_before`, `display_after`, `display_effect` | Displayed temperatures before and at the latest observation, and how smoothing affected the reading. |
| `equipment_changes` | Observed burner or element status changes during the incident, such as `element1_on`. |

For the opening Enhanced example, `decision` goes from `pending` to `rejected`, and
`display_effect` is `held`. If the jump persists, the decision can become `confirmed` while the
display effect is `attenuated`. Standard can report `decision: none` and `display_effect: median_suppressed`.

## Storage and restart behavior

The Python library detects incidents, groups updates by ID, expires records and calculates rankings.
Home Assistant keeps one tracker per geyser. It saves compact snapshots locally and restores them
after a restart or reload. The short raw buffers start fresh. Changing the smoothing mode keeps the
retained summaries.

Home Assistant excludes `top_1`, `top_2`, `top_3` and `last_incident` from Recorder history.
The numeric state and counts follow the user's Recorder settings. The tracker can therefore drop a
detailed incident after 24 hours while a historical chart still shows the largest swing reported that day.

## Reproduce the spike in Python

This offline example uses pyezgeyser 0.4.0. It feeds 30 steady readings, two high samples and a
recovery through Enhanced mode.

```python
from pyezgeyser import (
    GeyserSmoother, OutlierFilter, QuickStatus, Smoothing,
    TankSensor, TemperatureAnomalyTracker, TemperatureSmoothing,
)

tracker = TemperatureAnomalyTracker(retention_hours=24, window_seconds=60, threshold=2, top_count=3)
settings = TemperatureSmoothing(outlier_filter=OutlierFilter())
smoother = GeyserSmoother(Smoothing(temperature=settings), monitoring=tracker.monitoring)
unsubscribe = smoother.add_anomaly_listener(tracker.record)

for second, value in enumerate([55.0] * 30 + [61.0, 61.0, 55.0]):
    status = QuickStatus(
        top=55.0, top_ok=True, bottom=value, bottom_ok=True, target_temp=55.0,
        burner1=False, burner2=False, element1=False, element2=False,
        source_code=2, boost=False,
    )
    smoother.quick_status(status, at=second)

bottom = tracker.summary(TankSensor.BOTTOM)
print(bottom.total_incidents, bottom.rejected_samples, bottom.top_swings[0].variation)
# 1 2 6.0
unsubscribe()
```

Use one smoother and tracker per geyser. Feed each fresh reading once. The `quick_status` and
`diagnostics` methods share the probe histories. A custom listener receives immutable
`TemperatureAnomaly` snapshots with phases `detected`, `updated` and `resolved` under the same
incident ID. Callbacks run synchronously, so keep file and network operations outside the listener.

- `tracker.summary(sensor)` returns counts and rankings for one probe. The tracker properties
  `total_incidents`, `rejected_samples` and `top_swings` cover both probes together.
- Use `tracker.snapshot()` and `tracker.restore(records)` to save and reload JSON-compatible
  records. The library uses Celsius and Unix timestamps.
- To tune the noise check, pass a `TemperatureMonitoring` instance with `noise_threshold` and
  `noise_duration` to the smoother's `monitoring` argument. Keep `threshold` and `window_seconds`
  consistent with the tracker.

See the [detector and tracker](../src/pyezgeyser/anomalies.py) and the
[Home Assistant reporting code](https://github.com/basghar/home-assistant-ezgeyser/blob/v0.10.2/custom_components/ezgeyser/sensor.py).
