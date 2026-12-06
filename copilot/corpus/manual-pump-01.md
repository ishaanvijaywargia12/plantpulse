# pump-01 operating and maintenance manual

## Overview
pump-01 is a 2-pole centrifugal cooling-water pump driven by a 50 Hz induction motor
(synchronous speed 3000 rpm). It runs at a steady load around the clock. Motor current,
bearing-housing vibration (RMS velocity), motor winding temperature and shaft speed are
read by the PLC and polled twice a second.

## Normal operating ranges
Healthy values measured at normal load:
- Temperature: 48–51 °C (typical 49.6 °C, sample-to-sample noise about ±0.7 °C).
- Vibration: 1.6–2.2 mm/s RMS (typical 1.9 mm/s). ISO 10816 zone A/B.
- Current: 14–16.5 A (typical 15.3 A).
- Speed: 2955–2970 rpm (typical 2962 rpm; slip about 1.3%).
A value outside these ranges for more than a few seconds deserves a look. A value that does
not move at all is an instrument problem, not a process one: see the instrumentation guide.

## Overheating
Symptom: winding temperature climbs well above 51 °C while current stays in its normal
range. With a thermal time constant of about 3 minutes, a cooling failure shows as a steady
climb over several minutes, levelling off 20–35 °C above normal.
Likely causes, most common first:
1. Blocked or clogged motor fan cover (lint, leaves, insulation debris).
2. Fan blade damaged or loose on the shaft.
3. Ambient air around the pump room too hot (ventilation louvres closed).
Actions:
1. Check the fan cover and clear the air path. Do not remove guards while running.
2. If temperature exceeds 85 °C, stop the pump and switch to standby pump-02.
3. After clearing, confirm temperature falls back toward 50 °C within about 10 minutes.
If current is also high, the cause is overload (e.g. a throttled discharge valve), not
cooling: check the valve line-up before the motor.

## High vibration and bearing wear
Symptom: vibration rises above 2.2 mm/s and keeps growing, often slowly at first and then
faster. Bearing friction adds a few degrees of temperature, but temperature stays far below
an overheating event.
Likely causes: rolling-element bearing wear (most common on this pump), lubrication
starvation, misalignment after maintenance, impeller imbalance from debris.
Actions:
1. Compare with the vibration guide zones. Above 4.5 mm/s (zone D) plan a stop.
2. Regrease the drive-end and non-drive-end bearings with the specified grease (see
   lubrication schedule). Do not over-grease.
3. If vibration keeps rising after regreasing, replace the bearings at the next planned stop
   and check alignment.

## Lubrication schedule
Drive-end and non-drive-end bearings: regrease every 2000 running hours, 12 g each, with
lithium-complex NLGI 2 grease. Record each regrease in the maintenance log.

## Instrument faults
A temperature, vibration, current or speed reading that drops out (bad quality) or freezes
at one value is an instrumentation problem, not a pump problem. Follow the instrumentation
guide; the pump can keep running while the transmitter is fixed, provided the other signals
are normal.
