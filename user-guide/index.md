# User Guide

This guide walks through everything Stream DaQ can do today, from defining a single check to running many monitoring tasks behind a REST API.

How Stream DaQ is organised

A **task** reads a stream, applies **checks** to it, and writes the results to an **output**. A **session** runs one or more tasks, each in its own process. You can build tasks in Python, or send them as JSON to the **REST API**.

```
flowchart LR
    S[Input source] --> I
    S --> W
    subgraph T[Task]
        I[Instant checks]
        W[Window checks]
    end
    I -->|per-row results| O1[Output]
    W -->|per-window results| O2["Output (_window)"]
```

- **Tasks and Sessions**

  ______________________________________________________________________

  Define what to monitor, and run it.

  [Read more](https://datalab-csd-auth.github.io/streamdaq/user-guide/tasks-and-sessions/index.md)

- **Instant Checks**

  ______________________________________________________________________

  Check every incoming row: ranges, sets, patterns, comparisons.

  [Read more](https://datalab-csd-auth.github.io/streamdaq/user-guide/instant-checks/index.md)

- **Window Checks**

  ______________________________________________________________________

  Check groups of rows over time: windows, grouping, late data.

  [Read more](https://datalab-csd-auth.github.io/streamdaq/user-guide/window-checks/index.md)

- **Measures**

  ______________________________________________________________________

  The full list of built-in measures for window checks.

  [Read more](https://datalab-csd-auth.github.io/streamdaq/user-guide/measures/index.md)

- **Assessments**

  ______________________________________________________________________

  How to say what a "good" value is with `must_be`.

  [Read more](https://datalab-csd-auth.github.io/streamdaq/user-guide/assessments/index.md)

- **Inputs and Outputs**

  ______________________________________________________________________

  Read from Kafka, MQTT, files and more; write results anywhere.

  [Read more](https://datalab-csd-auth.github.io/streamdaq/user-guide/inputs-and-outputs/index.md)

- **Compact Data**

  ______________________________________________________________________

  Monitor compact IoT messages in the EVB format.

  [Read more](https://datalab-csd-auth.github.io/streamdaq/user-guide/compact-data/index.md)

- **Custom Code**

  ______________________________________________________________________

  Your own measures, assessments, sources and sinks.

  [Read more](https://datalab-csd-auth.github.io/streamdaq/user-guide/custom-code/index.md)

- **REST API and CLI**

  ______________________________________________________________________

  Run Stream DaQ as a service and manage tasks over HTTP.

  [Read more](https://datalab-csd-auth.github.io/streamdaq/user-guide/rest-api/index.md)

- **Hot-swapping and Persistence**

  ______________________________________________________________________

  Change running tasks and survive restarts.

  [Read more](https://datalab-csd-auth.github.io/streamdaq/user-guide/hot-swapping/index.md)

- **Logging**

  ______________________________________________________________________

  Control Stream DaQ's own logs.

  [Read more](https://datalab-csd-auth.github.io/streamdaq/user-guide/logging/index.md)

- **Advanced Examples**

  ______________________________________________________________________

  Complete examples combining several features.

  [Read more](https://datalab-csd-auth.github.io/streamdaq/user-guide/advanced-examples/index.md)

- **Good to Know**

  ______________________________________________________________________

  Practical notes, such as running tasks in Jupyter.

  [Read more](https://datalab-csd-auth.github.io/streamdaq/user-guide/good-to-know/index.md)
