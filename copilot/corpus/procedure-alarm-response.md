# Alarm response procedure

## Reading an alarm
Each alarm names a machine, the detector that raised it and the signal it blames:
- `rules` alarms are signal-quality alarms: a bad-quality (NULL) reading, or a reading frozen
  for longer than any healthy run. They point to instrumentation, not to the machine.
- `ewma` alarms mean a signal moved far (more than 6 standard deviations) from its recent
  normal level. They point to a change in the process, such as heat or vibration.
- `limit` alarms mean the 60-second mean of vibration passed twice the machine's healthy level,
  or 4.5 mm/s. They catch wear that grows too slowly for `ewma`.
An alarm stays open until its signal has been normal for 30 seconds, so it can remain open
while a machine recovers.

## First response
1. Look at the blamed signal over the last 30–60 minutes and compare with the machine's
   normal range in its manual.
2. Check the machine's other signals: are they normal, or do they move together?
3. Decide whether it is an instrument fault or a process fault (see the instrumentation
   guide) before sending a mechanic.
4. Check the maintenance log for recent work on that machine.

## When no fault is found
If all signals are inside their normal ranges and there are no open alarms, record "no fault
found" with the time and the values checked. Do not order parts or stop a healthy machine on
a hunch. Ask the operator for more detail (noise, smell, leaks) and recheck later.

## Safety
Lock out and tag out before any hands-on inspection of a running machine. Never remove a fan
cover or coupling guard while the machine can start.
