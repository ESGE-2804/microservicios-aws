FROM golang:1.25-bookworm AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY main.go storage.go ./
RUN CGO_ENABLED=1 go build -mod=readonly -o /orders-api .
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=build /orders-api /usr/local/bin/orders-api
ENV DB_PATH=/data/orders.db
EXPOSE 8002
CMD ["orders-api"]
