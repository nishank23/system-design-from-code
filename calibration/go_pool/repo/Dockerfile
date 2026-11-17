FROM golang:1.23 AS build
WORKDIR /src
COPY go.mod main.go ./
RUN go mod tidy && CGO_ENABLED=0 go build -o /items .

FROM gcr.io/distroless/static-debian12
COPY --from=build /items /items
CMD ["/items"]
