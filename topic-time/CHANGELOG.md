# topic-time changelog

## 0.3.2

- Restores Python 3.9+ compatibility, including trailing `Z` sync timestamps.

## 0.3.1

- Raw searches limit gzip memory use and protect cached misses with a private local key.

## 0.3.0

- Use `--cache-search` to skip inflating unchanged gzip files ruled out by the previous keyword search.

## 0.2.0

- Reports show each mirrored host’s sync time or incomplete coverage without exposing host names.

## 0.1.2

- Requires Python 3.12 or newer.

## 0.1.1

- Counts the whole run of a tool or subagent that the agent waits for as assistant time, even when the subagent pauses for more than five minutes, lists an issue once in `worklogs --issues` however its key is spelled, and flags sessions of exactly two days as the docs say.

## 0.1.0

- Searches the whole archive in under a minute by scanning the raw logs in parallel and parsing only sessions that may match.
