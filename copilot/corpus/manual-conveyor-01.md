# conveyor-01 operating and maintenance manual

## Overview
conveyor-01 is the raw-material belt conveyor, driven by a 4-pole 50 Hz induction motor
through a gearbox. Its load comes and goes as batches of material pass, so current and speed
swing in a regular cycle. That swing is normal and is not a fault.

## Normal operating ranges
Healthy values measured over full batch cycles:
- Temperature: 44–47 °C (typical 45.3 °C).
- Vibration: 1.8–2.8 mm/s RMS (typical 2.3 mm/s). ISO 10816 zone B, normal for this drive.
- Current: 5.5–9.1 A, cycling with the batches (typical 7.8 A).
- Speed: 1457–1489 rpm, dropping slightly under load (typical 1469 rpm).
A frozen or missing value is an instrument problem: see the instrumentation guide.

## Overheating
Symptom: motor temperature climbs above 47 °C over several minutes (time constant about
4 minutes) while current keeps cycling in its normal range.
Likely causes: material spillage packed around the motor fan cover, failed fan, belt
slipping on the drive pulley (which also heats the pulley).
Actions:
1. Clear spillage from the fan cover and the motor surroundings. Lock out first: the belt
   can start without warning.
2. Check belt tension and the drive pulley lagging.
3. Stop the conveyor if temperature exceeds 80 °C.

## High vibration and bearing wear
Symptom: vibration grows beyond 2.8 mm/s and keeps rising, independent of the batch cycle.
Likely causes: gearbox input bearing or motor bearing wear, worn coupling insert, loose
mounting bolts.
Actions:
1. Above 4.5 mm/s (zone D) stop at the next opportunity.
2. Check mounting bolts and the coupling insert.
3. Regrease the motor bearings; check the gearbox oil level.
4. Replace the worn bearing if vibration keeps rising.

## Lubrication schedule
Motor bearings: regrease every 2500 running hours, 10 g each. Gearbox: check oil level
weekly, change oil every 8000 hours.

## Instrument faults
Missing or frozen readings come from the transmitter, cabling or PLC input card. Follow the
instrumentation guide. Speed and current naturally vary with the batch cycle on this
conveyor, so a perfectly constant speed or current reading is a strong sign of a frozen
value.
