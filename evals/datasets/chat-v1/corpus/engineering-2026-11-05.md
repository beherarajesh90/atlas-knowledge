# #engineering on 2026-11-05

Slack messages. Times are UTC.

11:20 Emma: We're moving the job queue from Redis lists to streams next sprint.

11:26 Finn, replying to Emma: Why streams?

11:34 Emma, following up: We lose jobs when a worker dies mid-task. Streams keep them until they're acknowledged.

17:00 Emma: Release freeze starts 18 December and lifts 4 January. Only security fixes in between.
