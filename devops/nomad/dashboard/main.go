package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"log"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"sync"
	"syscall"
	"time"

	"github.com/google/uuid"
	_ "github.com/lib/pq"
	"github.com/minio/minio-go/v7"
	"github.com/minio/minio-go/v7/pkg/credentials"
)

const pageSize = 50
const reserve = 8 << 30

var cost = map[string]int64{"million": 4096, "ordinary": 131072, "heavy": 2097152, "annuity": 131072, "floating": 131072, "prepayment": 131072, "dense": 2097152}

const maxDeals = 10000000

type object = map[string]any
type dashboard struct {
	db   *sql.DB
	s3   *minio.Client
	date string
	busy sync.Mutex
}

func main() {
	date := os.Getenv("BASELINE_REPORT_DATE")
	if date == "" {
		date = "2026-11-28"
	}
	if _, err := time.Parse(time.DateOnly, date); err != nil {
		log.Fatal(err)
	}
	pg := url.URL{Scheme: "postgres", Host: "postgres", Path: "/control_plane", User: url.UserPassword(os.Getenv("POSTGRES_USER"), os.Getenv("POSTGRES_PASSWORD")), RawQuery: "sslmode=disable&default_transaction_read_only=on&statement_timeout=10000&connect_timeout=10"}
	db, err := sql.Open("postgres", pg.String())
	if err != nil {
		log.Fatal(err)
	}
	db.SetMaxOpenConns(10)
	endpoint, err := url.Parse(os.Getenv("S3_ENDPOINT"))
	if err != nil || endpoint.Host == "" {
		log.Fatal("invalid S3_ENDPOINT")
	}
	s3, err := minio.New(endpoint.Host, &minio.Options{Creds: credentials.NewStaticV4(os.Getenv("S3_ACCESS_KEY_ID"), os.Getenv("S3_SECRET_ACCESS_KEY"), ""), Secure: endpoint.Scheme == "https", Region: os.Getenv("S3_REGION"), BucketLookup: minio.BucketLookupPath})
	if err != nil {
		log.Fatal(err)
	}
	srv := http.Server{Addr: ":8091", Handler: &dashboard{db: db, s3: s3, date: date}, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 60 * time.Second, IdleTimeout: 60 * time.Second}
	log.Fatal(srv.ListenAndServe())
}

func freeSpace() (int64, error) {
	var stat syscall.Statfs_t
	err := syscall.Statfs(os.TempDir(), &stat)
	return int64(stat.Bavail) * int64(stat.Bsize), err
}

var invalid = errors.New("Проверьте параметры запроса")

const uploadPath = "/api/v1/calculations/import-csv"

func (d *dashboard) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	status, data, err := d.route(w, r)
	if err != nil {
		if status == 0 {
			status = 502
			log.Printf("%s: %v", r.URL.Path, err)
			err = errors.New("Ошибка сервиса. Проверьте журнал dashboard.")
		}
		data = object{"error": err.Error()}
		if r.URL.Path == uploadPath {
			data = object{"message": err.Error()}
		}
	}
	w.WriteHeader(status)
	if err := json.NewEncoder(w).Encode(data); err != nil {
		log.Print(err)
	}
}

func (d *dashboard) route(w http.ResponseWriter, r *http.Request) (int, any, error) {
	if r.Method == "POST" {
		switch r.Header.Get("Origin") {
		case "https://curves-dev.faberge-eggs.ru", "http://127.0.0.1:61945":
		default:
			return 403, nil, errors.New("Запуск разрешён только из интерфейса стенда")
		}
		if r.URL.Path != uploadPath && r.URL.Path != "/dashboard/generate" {
			return 404, object{}, nil
		}
		if !d.busy.TryLock() {
			return 409, nil, errors.New("Дождитесь окончания загрузки портфеля.")
		}
		defer d.busy.Unlock()
		if r.URL.Path == uploadPath {
			return d.upload(w, r)
		}
		return d.generate(r)
	}
	if r.Method != "GET" {
		return 405, object{}, nil
	}
	ctx, cancel := context.WithTimeout(r.Context(), 30*time.Second)
	defer cancel()
	q := r.URL.Query()
	var data any
	var err error
	run := q.Get("run")
	if run != "" {
		id, e := uuid.Parse(run)
		if e != nil {
			return 400, nil, invalid
		}
		run = id.String()
	}
	switch r.URL.Path {
	case "/dashboard/runs":
		data, err = d.runs(ctx, q.Get("snapshot"))
	case "/dashboard/deals":
		data, err = d.cards(ctx, run, q.Get("ids"))
	case "/dashboard/table":
		offset := 0
		if q.Get("offset") != "" {
			offset, err = strconv.Atoi(q.Get("offset"))
		}
		if err != nil || offset < 0 || offset > 1_000_000_000 {
			return 400, nil, invalid
		}
		data, err = d.table(ctx, q.Get("name"), run, offset)
	default:
		return 404, object{}, nil
	}
	if errors.Is(err, invalid) {
		return 400, nil, invalid
	}
	if err != nil {
		return 0, nil, err
	}
	return 200, data, nil
}

func (d *dashboard) runs(ctx context.Context, snapshot string) (object, error) {
	query := "SELECT id,snapshot_id,body->>'state',body->>'total_deals',body->>'report_dttm',updated_at FROM cp_runs"
	var args []any
	if snapshot != "" {
		query += " WHERE snapshot_id=$1"
		args = append(args, snapshot)
	} else {
		query += " ORDER BY updated_at DESC,id"
	}
	result, err := d.query(ctx, query, args...)
	if err != nil {
		return nil, err
	}
	free, err := freeSpace()
	if err != nil {
		return nil, err
	}
	limits := map[string]int{}
	for p := range cost {
		limits[p] = maxDeals
	}
	return object{"runs": result.Rows, "tables": tables, "limits": limits, "date": d.date, "storage": object{"free": free, "reserve": reserve, "cost": cost}}, nil
}
