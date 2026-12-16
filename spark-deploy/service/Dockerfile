FROM golang:1.26-alpine@sha256:b82b693a5d1505a9addd21e8ffdd78df3911b2d2189f355418aa5cd13f3a7031 AS build
WORKDIR /src
COPY go.mod main.go ./
RUN CGO_ENABLED=0 GOTOOLCHAIN=local GOPROXY=off go build -trimpath -buildvcs=false -ldflags="-s -w" -o /route .

FROM scratch
COPY --from=build /route /route
USER 65532:65532
ENTRYPOINT ["/route"]
CMD ["serve"]
