# One image for all five source simulators; the ECS task picks one with GENERATOR=<name>.
FROM python:3.12-slim AS build
WORKDIR /src
COPY pyproject.toml ./
COPY insurtech_gen ./insurtech_gen
RUN pip wheel --no-cache-dir --wheel-dir /wheels .

FROM python:3.12-slim
RUN useradd --create-home --uid 10001 app
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl && rm -rf /wheels
USER app
ENV PYTHONUNBUFFERED=1
# ECS sends SIGTERM on stop; the runner drains buffered events before exiting.
STOPSIGNAL SIGTERM
ENTRYPOINT ["insurtech-gen"]
