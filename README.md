# state-extremes-data

Feed for the **State Extremes** app on the Glance Dev Network: for each of
the 50 states, the hottest and coldest spots so far today (with the time
each was measured), the coolest high and warmest low, top gust, biggest
temperature swing, driest air, rain totals and snow reports, plus small
pixel maps and the state flag for the app.

- `feed` branch: `<ST>.json` per state and `index.json`, rebuilt every 15 minutes.
- `model/build_feed.py`: the builder. Each run fetches only new readings
  (IEM ASOS airports in one request, IEM HADS gauges in batches, NWS local
  storm reports) and keeps the day's readings in the Actions cache.
- `model/stations.json`, `maps.json`, `flags.json`: built by `tools/`.
- `model/state/last.json`: each state's most recent rain and snow.

Glitch filtering: spikes against a station's own readings, stuck sensors,
gauges that disagree with nearby airports (Celsius gauges are converted),
sun-heated gauges, highs and lows far off the 6 nearest stations
(elevation-adjusted), and rain totals no neighbour backs up.

Data: Iowa Environmental Mesonet (mesonet.agron.iastate.edu), NWS, Census
gazetteer. Flags: public-domain renders from Wikimedia Commons.
