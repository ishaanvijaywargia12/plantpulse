# Instrumentation and signal-quality guide

## How bad quality is reported
Each PLC register holds a scaled 16-bit value. When a transmitter fails or its 4–20 mA loop
is open, the PLC writes the sentinel 0xFFFF. The collector forwards it as bad quality, and the
database stores NULL. A NULL reading means "no valid measurement", never "zero".

## Sensor dropout (bad-quality readings)
Symptom: one signal goes NULL (bad quality) for seconds to minutes, while the other signals
of the same machine stay normal.
Likely causes: loose or corroded connector at the transmitter, broken loop wiring, loss of
loop power, failed transmitter, faulty PLC analog input channel.
Actions:
1. Check the other signals of the same machine. If they are normal, the machine itself is
   most likely healthy; keep it running.
2. Inspect the transmitter connector and the junction box for the affected signal.
3. Measure the loop current at the PLC terminal (should be 4–20 mA).
4. Replace the transmitter if the loop is intact but the reading stays bad.
Do not raise a mechanical work order for a dropout alone.

## Stuck or frozen readings
Symptom: one signal reports exactly the same value sample after sample, while a healthy
signal always shows some noise. Healthy noise at the 2 Hz poll rate:
- Temperature varies by a few hundredths to tenths of a degree between samples.
- Vibration varies by about 0.05–0.15 mm/s.
- Current varies by about 0.5–1 A; speed by a few rpm (more on the conveyor, which cycles).
A run of dozens of identical values on any of these signals is not physically plausible.
Likely causes: transmitter frozen (internal fault, firmware hang), PLC holding the last good
value after an input fault, a forced value left in the PLC after testing.
Actions:
1. Confirm the frozen value with the other signals: they keep moving normally.
2. Check the PLC for forced values on that input.
3. Power-cycle or replace the transmitter.
A frozen reading hides the real process value, so treat that variable as unmonitored until it
is fixed: check it locally (portable thermometer, vibration pen) if the machine is critical.

## Telling an instrument fault from a process fault
- A process fault changes the physics: values move smoothly, other signals often respond
  (bearing friction warms the motor; overload raises current).
- An instrument fault affects one signal only and looks unphysical: a jump to NULL, or a flat
  line with no noise.
- A real temperature rise takes minutes (thermal lag); a step change within one or two
  samples is almost always an instrument problem.
