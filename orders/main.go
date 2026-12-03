package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"io"
	"log"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"
)

type order struct {
	ID          int64  `json:"id"`
	Customer    string `json:"customer"`
	Description string `json:"description"`
	Status      string `json:"status"`
	CreatedAt   string `json:"created_at"`
}

type orderStore interface {
	health(context.Context) error
	list(context.Context) ([]order, error)
	create(context.Context, order) (order, error)
	get(context.Context, int64) (order, error)
	update(context.Context, int64, string) (order, error)
	delete(context.Context, int64) error
}

type api struct{ store orderStore }

func main() {
	store, err := openStore(context.Background())
	if err != nil {
		log.Fatal(err)
	}
	port := os.Getenv("PORT")
	if port == "" {
		port = "8002"
	}
	app := api{store: store}
	server := &http.Server{
		Addr: ":" + port, Handler: http.HandlerFunc(app.serve),
		ReadTimeout: 10 * time.Second, WriteTimeout: 15 * time.Second,
	}
	log.Printf("Orders API listening on %s", port)
	log.Fatal(server.ListenAndServe())
}

func reply(w http.ResponseWriter, status int, data any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	if err := json.NewEncoder(w).Encode(data); err != nil {
		log.Print(err)
	}
}

func fail(w http.ResponseWriter, status int, message string) {
	reply(w, status, map[string]string{"error": message})
}

func dbError(w http.ResponseWriter, err error) {
	if errors.Is(err, sql.ErrNoRows) {
		fail(w, 404, "Order not found")
		return
	}
	log.Print(err)
	fail(w, 500, "Database error")
}

func readJSON(w http.ResponseWriter, r *http.Request, data any) bool {
	decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 65536))
	if err := decoder.Decode(data); err != nil {
		fail(w, 400, "Invalid JSON body")
		return false
	}
	if err := decoder.Decode(new(any)); err != io.EOF {
		fail(w, 400, "Expected one JSON body")
		return false
	}
	return true
}

func (a api) serve(w http.ResponseWriter, r *http.Request) {
	log.Printf("Request method: %s", r.Method)
	switch r.URL.Path {
	case "/health":
		if r.Method != "GET" {
			methodNotAllowed(w, "GET")
			return
		}
		if err := a.store.health(r.Context()); err != nil {
			dbError(w, err)
			return
		}
		reply(w, 200, map[string]string{"service": "orders", "status": "ok"})
	case "/orders":
		switch r.Method {
		case "GET":
			a.list(w, r)
		case "POST":
			a.create(w, r)
		default:
			methodNotAllowed(w, "GET, POST")
		}
	default:
		rawID, ok := strings.CutPrefix(r.URL.Path, "/orders/")
		if !ok || strings.Contains(rawID, "/") {
			fail(w, 404, "Route not found")
			return
		}
		id, err := strconv.ParseInt(rawID, 10, 64)
		if err != nil || id < 1 {
			fail(w, 400, "Invalid ID")
			return
		}
		a.item(w, r, id)
	}
}

func methodNotAllowed(w http.ResponseWriter, allow string) {
	w.Header().Set("Allow", allow)
	fail(w, 405, "Method not allowed")
}

func (a api) list(w http.ResponseWriter, r *http.Request) {
	items, err := a.store.list(r.Context())
	if err != nil {
		dbError(w, err)
		return
	}
	reply(w, 200, items)
}

func (a api) create(w http.ResponseWriter, r *http.Request) {
	var data struct {
		Customer    string `json:"customer"`
		Description string `json:"description"`
	}
	if !readJSON(w, r, &data) {
		return
	}
	customer, description := strings.TrimSpace(data.Customer), strings.TrimSpace(data.Description)
	if customer == "" || len(customer) > 120 || description == "" || len(description) > 2000 {
		fail(w, 400, "Invalid customer or description")
		return
	}
	item, err := a.store.create(r.Context(), order{
		Customer: customer, Description: description, Status: "pending", CreatedAt: time.Now().UTC().Format(time.RFC3339),
	})
	if err != nil {
		dbError(w, err)
		return
	}
	reply(w, 201, item)
}

func (a api) item(w http.ResponseWriter, r *http.Request, id int64) {
	ctx := r.Context()
	var item order
	var err error
	switch r.Method {
	case "GET":
		item, err = a.store.get(ctx, id)
	case "PATCH":
		var data struct {
			Status string `json:"status"`
		}
		if !readJSON(w, r, &data) {
			return
		}
		switch data.Status {
		case "pending", "processing", "shipped", "cancelled":
		default:
			fail(w, 400, "Invalid status")
			return
		}
		item, err = a.store.update(ctx, id, data.Status)
	case "DELETE":
		err := a.store.delete(ctx, id)
		if err != nil {
			dbError(w, err)
			return
		}
		reply(w, 200, map[string]bool{"deleted": true})
		return
	default:
		methodNotAllowed(w, "GET, PATCH, DELETE")
		return
	}
	if err != nil {
		dbError(w, err)
		return
	}
	reply(w, 200, item)
}
