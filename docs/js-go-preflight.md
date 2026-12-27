# JavaScript and Go offline preflight

Run from the checkout root with Docker running, Python dependencies installed, and local Git object snapshots under `logs/snapshots/<task-id>`.

```sh
python -m benchmarks.tools.multilang_preflight
```

The default uses the Docker image IDs saved under `logs/lang10/<task-id>/image`. On a new machine, first make the base images listed in the task files available locally and add `--prepare` to the command. Only preparation needs registry access. It uses the parent manifests, missing test-only npm dev dependencies and disabled npm lifecycle scripts. Use the same image IDs for repeat comparisons, since registry resolution can change. Append one or more of the selected task IDs to restrict a run.

Each dev task runs in three separate network-disabled containers. The first records the failures on the parent revision with the regression test overlay. The agent preflight must reproduce the same named failures and prior passes. The independent upstream control must pass those cases, with byte-identical regression test files. The control runs after the agent container is removed. These checks never invoke a repair model.

Logs and result JSON are stored under `logs/lang10/<task-id>/`. The test command uses the Mocha JSON reporter, Node TAP or verbose uncached Go test output. Other JavaScript runners have not been validated. These checks measure reproduction and scoring, not autonomous repairs.
