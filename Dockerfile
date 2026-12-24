FROM rust:1-slim-bookworm AS build
WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake perl \
    && rm -rf /var/lib/apt/lists/*
COPY Cargo.toml Cargo.lock ./
COPY src/ src/
RUN cargo build --locked --release

FROM debian:bookworm-slim
WORKDIR /app
COPY --from=build /build/target/release/tartarus /usr/local/bin/tartarus
ENV DND_DB_PATH=/app/data/dnd.db
VOLUME ["/app/data"]
CMD ["tartarus"]
