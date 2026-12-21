# Temperature smoothing algorithms

The top and bottom tank sensors each have their own filter. In ezGeyser Direct, choose **Settings →
Devices & services → ezGeyser Direct → Configure → Temperature filtering** for the geyser. The setting
applies to both sensors. The examples use the presets in ezGeyser Direct 0.10.2 and pyezgeyser 0.4.0.

Imagine the tank sensor has been reading **55.0 °C** for half a minute. Suddenly it reports **58.0 °C**.
Should the display move? What if the next reading is back at 55.0 °C? What if the next eight readings
are all 58.0 °C?

The three smoothing levels differ in how much evidence they need before acting on a sudden change.
**Standard** usually responds first to large jumps. **Enhanced** waits for a large jump or dip to persist. **Aggressive**
also checks smaller jumps and waits longer. All three use the same settings for gradual heating and cooling.

## What you would see

These examples use simulated readings taken once a second, starting with 30 readings at 55.0 °C.
The table shows the temperatures each level displays when the sensor jumps to 58.0 °C and stays there.
Bold marks the first display change in each column.

| Consecutive high reading | Sensor | Standard | Enhanced | Aggressive |
|---|---:|---:|---:|---:|
| 1st | 58.0 °C | 55.0 °C | 55.0 °C | 55.0 °C |
| 3rd | 58.0 °C | **55.3 °C** | 55.0 °C | 55.0 °C |
| 5th | 58.0 °C | 55.8 °C | **55.8 °C** | 55.0 °C |
| 8th | 58.0 °C | 56.2 °C | 56.2 °C | **56.2 °C** |

Now suppose the sensor returns to 55.0 °C after just **three** high readings. Standard briefly reaches
55.8 °C. Enhanced and Aggressive stay at 55.0 °C throughout. The same waiting period that keeps a brief
spike off the display also delays the first visible sign of a lasting change.

## How the three levels compare

Each tank sensor has its own history. An **accepted reading** is one the filter has allowed into the
smoothing calculation. A **flagged reading** is one it has set aside while it checks a possible jump or dip.
With filtering **Off**, the display shows the sensor's raw temperature whenever the sensor is valid.

To compare the raw and filtered temperatures side by side, enable **Temperature top raw** or
**Temperature bottom raw** under the geyser's hidden entities. In the project's measurements, a raw
sensor generated about 2,600 history rows per hour. Standard typically produced 5 to 15 rows per hour
while the tank was idle or cooling, and a few per minute during heating.

| Step | Purpose | Standard (default) | Enhanced | Aggressive |
|---|---|---|---|---|
| 1. Sensor validity and history reset | Show unknown on a fault. Reset after a gap of more than 30 s. | Reset immediately on fault | Allow 3 s for recovery | Allow 3 s for recovery |
| 2. Hampel outlier check | Compare the jump with the last accepted reading and the recent median. Use at least 5 readings from the past 30 s. | Skipped | 2.0 °C minimum jump, noise threshold of `3 × 1.4826 × MAD` | 1.5 °C minimum jump, same noise threshold |
| 3. Persistence check | Count consecutive flagged readings on the same side of the median. | Skipped | 5 readings | 8 readings |
| 4. Rolling median | Pick the middle value to suppress isolated spikes and dips. | 5 readings | 5 readings | 5 readings |
| 5. Exponential moving average | Follow the median gradually. | 10 s time constant | 10 s time constant | 10 s time constant |
| 6. Deadband | Hold the display through small fluctuations. | 0.2 °C | 0.2 °C | 0.2 °C |
| 7. Rounding | Show one decimal place. | 0.1 °C | 0.1 °C | 0.1 °C |

Standard uses steps **1 and 4–7**. Enhanced and Aggressive use **all seven**. The five readings in step 4
serve a different purpose from the five or eight readings in step 3.

## Each step explained

### 1. Sensor validity and history reset

When a sensor reports a fault, all three levels immediately show **unknown** and cancel any pending
confirmation. Standard starts fresh with the next valid reading. Enhanced and Aggressive can reuse the
earlier readings if the sensor recovers within **3 seconds of the last accepted reading**.

For example, suppose the sensor has been steady at 55.0 °C, reports a fault, then reports 58.0 °C
the following second. Standard starts again at 58.0 °C. Enhanced and Aggressive remember the earlier
steady 55.0 °C and check the jump before moving the display.

All three start fresh after **more than 30 seconds** without an accepted reading. This keeps old
temperatures from influencing the display after a long gap. Changing the Home Assistant filtering
mode also starts the filters fresh on the next poll.

### 2. Hampel outlier check — does this reading look unusual?

Enhanced and Aggressive look back **30 seconds** and need at least **5 accepted readings** to make this
check. They ask two questions.

1. Did the temperature jump far enough from the **last accepted reading**? The minimum is 2.0 °C for
   Enhanced and 1.5 °C for Aggressive. A gradual climb of 0.1 °C per reading passes straight through.
2. Is the new reading also unusually far from the **middle of the recent readings**? The filter gives
   a sensor with more natural variation extra room before flagging a change.

For example, after a steady 55.0 °C, a reading of **56.7 °C** is a 1.7 °C jump. Enhanced accepts it
immediately. Aggressive sets it aside for confirmation. Both levels flag a jump from 55.0 °C to 58.0 °C.

Both conditions must hold. The second check adapts to how much the recent readings vary.

The filter sorts the readings by temperature, finds the middle value (the **median**), measures each
reading's distance from it, then takes the median of those distances. This is the **median absolute
deviation**, or **MAD**. The second check uses the larger of the minimum jump and `3 × 1.4826 × MAD`.
The factor 1.4826 puts MAD on a scale comparable to standard deviation for normally distributed noise.
The multiplier 3 sets the threshold at three times that estimate.
For a MAD of 0.1 °C, the formula gives about 0.44 °C, so the minimum jump applies. For a MAD of 0.5 °C,
the threshold rises to about 2.22 °C for both levels.

### 3. Persistence check — does the change last?

While a change is pending, the display holds its previous value. Each new flagged reading on the same
side of the recent median adds to the count. A return to normal discards the waiting readings. A switch
from a spike to a dip starts a new count.

For example, if the reading jumps from 55.0 °C to 58.0 °C, Enhanced accepts the change on the **5th**
high reading and Aggressive on the **8th**. At one reading per second, that is **4 or 7 seconds after
the first jump**. The filter then processes all the waiting readings in order, using their original
times. That is how Aggressive catches up to 56.2 °C in a single display update in the opening example.
Confirmation measures persistence. A disturbance that lasts long enough can also pass the check.

### 4. Rolling median — which value is in the middle?

The filter sorts the last five accepted readings by temperature and picks the middle one. Each new
reading replaces the oldest once the window is full. At startup, the filter uses the readings
available so far. With two or four readings, it averages the middle pair.

For example, consider two sets of five readings, shown in sorted order.

| Readings in °C | Middle value | Effect |
|---|---:|---|
| 55.0, 55.0, **55.0**, 55.0, 58.0 | 55.0 °C | One high reading has no effect. |
| 55.0, 55.0, **58.0**, 58.0, 58.0 | 58.0 °C | Three high readings move the median. |

This explains why Standard first responds on the third high reading. The next step determines how
far the display moves.

### 5. Exponential moving average — how quickly should the temperature move?

The first median initializes the average. Each subsequent accepted reading moves the average
partway toward the latest median. The longer the gap between readings, the larger the
step. A **10-second time constant** means the average closes about 63% of the gap in 10 seconds if
the median stays steady.

For example, at one-second intervals the average closes about **9.5%** of the remaining gap each time.
If the average is 55.0 °C and the median rises to 58.0 °C, the gap is 3.0 °C. The first step adds
about 0.285 °C, bringing the average to roughly **55.285 °C**.

For a gap of `t` seconds since the previous accepted reading, the weight is `1 − exp(−t / 10)`.
The filter adds `weight × (median − average)` to the average. This accounts for uneven polling intervals.

### 6. Deadband — is the change big enough to show?

The filter compares the running average with the last displayed temperature. The display updates
when the difference reaches **0.2 °C** in either direction. The average keeps moving between updates.

For example, with 55.0 °C on the display, an average of 55.12 °C leaves the display at 55.0 °C.
An average of 55.285 °C crosses the threshold and goes to the rounding step.

### 7. Rounding — what number appears?

The display rounds the average to the nearest **0.1 °C**. The filter keeps the full average for the
next calculation.

In the example above, **55.285 °C becomes 55.3 °C**. That is the first change you see under Standard
in the opening table.

## Try the three presets offline

This example uses simulated readings with pyezgeyser 0.4.0. It prints the eight displayed values for
each preset from the opening example.

```python
from pyezgeyser import OutlierFilter, TemperatureFilter, TemperatureSmoothing

presets = {
    "Standard": TemperatureSmoothing(),
    "Enhanced": TemperatureSmoothing(outlier_filter=OutlierFilter()),
    "Aggressive": TemperatureSmoothing(
        outlier_filter=OutlierFilter(min_deviation=1.5, confirmation_samples=8)
    ),
}

for name, settings in presets.items():
    sensor = TemperatureFilter(settings)
    for second in range(30):
        sensor.update(55.0, at=second)
    print(name, [sensor.update(58.0, at=second) for second in range(30, 38)])
```

## Configure smoothing in Python

Use one smoother per geyser. This example builds the Enhanced preset with the outlier parameters
spelled out. The values correspond to steps 1–3 above.

```python
from pyezgeyser import GeyserSmoother, OutlierFilter, Smoothing, TemperatureSmoothing

outliers = OutlierFilter(
    window_seconds=30,
    min_deviation=2.0,
    sigma_threshold=3.0,
    confirmation_samples=5,
    dropout_tolerance=3.0,
)
settings = Smoothing(temperature=TemperatureSmoothing(outlier_filter=outliers))
smoother = GeyserSmoother(settings)
```

Pass each fresh status to `smoother.quick_status(status)` to get a smoothed copy. The optional
`at` argument defaults to the monotonic clock. For automatic filtering, pass
`smoothing=settings` to `GeyserClient` when creating it. Apply the filter once per reading.

- `TemperatureSmoothing()` uses Standard. For outlier rejection alone, set
  `TemperatureSmoothing(outlier_filter=outliers, smooth=False)` to retain the precision of accepted values.
  `Smoothing(temperature=None)` disables temperature filtering.
- `/quickStatus` and `/data` share the top and bottom filters. The reported `current_temp` and
  `master_temp` follow the sensor they copy. The temperature from `/liveData` has its own filter.
  The `raw` field keeps the original device data.
- Wi-Fi signal strength uses an independent `RssiSmoothing` filter shared across reads. It rounds
  to 5 dBm steps and requires 1 dBm past the midpoint before switching steps. A missing reading shows
  as unknown immediately. Set `Smoothing(rssi=None)` to keep the original signal strength.

A steady display can hide a large raw swing. To see which readings were rejected and how the
integration reports them, see [Temperature anomaly detection and reporting](TEMPERATURE_ANOMALIES.md).

The [filter implementation](../src/pyezgeyser/smoothing.py) defines the calculations.
The [Home Assistant presets](https://github.com/basghar/home-assistant-ezgeyser/blob/v0.10.2/custom_components/ezgeyser/const.py)
select the settings for each mode.
