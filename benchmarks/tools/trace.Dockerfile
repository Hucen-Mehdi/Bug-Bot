FROM bugbot-recovery-python:with-dev
RUN --mount=type=bind,target=/wheels python -m pip install --no-index --no-deps --no-cache-dir --require-hashes --find-links=/wheels -r /wheels/requirements.txt
