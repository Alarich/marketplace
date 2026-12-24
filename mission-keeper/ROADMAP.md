# Mission Keeper roadmap

## Decide whether to keep it

Run it for two weeks or until 40 alerts are rated with `assess`, whichever comes first. Then check `stats --since` for that period:

- keep it if at least 40% of the rated alerts were useful and at most 10% were wrong;
- otherwise remove the plugin.
