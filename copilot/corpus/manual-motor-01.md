# motor-01 operating and maintenance manual

## Overview
motor-01 is a 4-pole, 50 Hz induction motor (synchronous speed 1500 rpm) driving the
process air compressor. It runs at a steady, fairly high load. It is the largest drive in the
plant and has the slowest thermal response (time constant about 5 minutes).

## Normal operating ranges
Healthy values measured at normal load:
- Temperature: 55–58.5 °C (typical 56.6 °C).
- Vibration: 1.25–1.75 mm/s RMS (typical 1.5 mm/s). ISO 10816 zone A/B.
- Current: 24.5–29.5 A (typical 27 A).
- Speed: 1472–1483 rpm (typical 1477 rpm).
A value outside these ranges for more than a few seconds deserves a look. A frozen or
missing value is an instrument problem: see the instrumentation guide.

## Overheating
Symptom: winding temperature climbs above 58.5 °C over 5–15 minutes, with current normal.
Because this motor responds slowly, a cooling failure can take 10 minutes to show its full
effect, and recovery after the cause is cleared is just as slow.
Likely causes: blocked fan cover or cooling fins (the compressor room is dusty), failed
room extraction fan, high ambient temperature in summer.
Actions:
1. Inspect and clean the fan cover and cooling fins. Check the room extraction fan.
2. If temperature exceeds 95 °C (class F insulation, alarm limit), unload the compressor and
   stop the motor.
3. Expect temperature to take 15–20 minutes to settle after the cause is cleared; an alarm
   that stays open during this recovery does not mean the fix failed.

## High vibration and bearing wear
Symptom: vibration grows above 1.75 mm/s, typically accelerating over minutes to hours;
temperature may rise by a few degrees from bearing friction.
Likely causes: bearing wear, loss of lubrication, coupling misalignment, soft foot.
Actions:
1. Above 2.8 mm/s (zone C) schedule an inspection; above 4.5 mm/s (zone D) stop at the next
   opportunity.
2. Regrease both bearings (see lubrication schedule).
3. Check coupling alignment with a laser tool if the motor was recently disturbed.
4. Replace bearings if vibration keeps growing after regreasing.

## Lubrication schedule
Regrease both bearings every 1500 running hours, 20 g each, polyurea NLGI 2 grease.

## Instrument faults
Missing (bad-quality) or frozen readings on motor-01 come from the transmitter, cabling or
PLC input card. Follow the instrumentation guide. Keep running if the remaining signals are
healthy.
