package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"slices"
	"strings"
	"time"

	"github.com/google/uuid"
)

const payments = "default.report_payments"

var tables = []string{"public.cp_runs", "public.cp_batches", "public.cp_tasks", "public.cp_accepted_attempts", "public.cp_reports", "public.cp_report_imports", "public.zimmes_schema_migrations", "worker_results.accepted_cashflow", "worker_results.accepted_pv", payments, "raw", "curated", "quarantine", "curves"}

type grid struct {
	Columns []string `json:"columns"`
	Rows    [][]any  `json:"rows"`
	More    bool     `json:"more"`
}

func (g grid) page() grid {
	if len(g.Rows) > pageSize {
		g.Rows = g.Rows[:pageSize]
		g.More = true
	}
	return g
}

func (d *dashboard) query(ctx context.Context, query string, args ...any) (grid, error) {
	g := grid{Rows: [][]any{}}
	rows, err := d.db.QueryContext(ctx, query, args...)
	if err != nil {
		return g, err
	}
	defer rows.Close()
	g.Columns, err = rows.Columns()
	if err != nil {
		return g, err
	}
	types, err := rows.ColumnTypes()
	if err != nil {
		return g, err
	}
	dest := make([]any, len(g.Columns))
	for rows.Next() {
		row := make([]any, len(dest))
		for i := range row {
			dest[i] = &row[i]
		}
		if err := rows.Scan(dest...); err != nil {
			return g, err
		}
		for i, v := range row {
			switch x := v.(type) {
			case []byte:
				switch types[i].DatabaseTypeName() {
				case "JSON", "JSONB":
					row[i] = json.RawMessage(x)
				default:
					row[i] = string(x)
				}
			case time.Time:
				layout := "2006-01-02 15:04:05"
				if x.Nanosecond() != 0 {
					layout += ".000000"
				}
				row[i] = x.Format(layout + "-07:00")
			}
		}
		g.Rows = append(g.Rows, row)
	}
	return g, rows.Err()
}

func (d *dashboard) table(ctx context.Context, name, run string, offset int) (grid, error) {
	if !slices.Contains(tables, name) {
		return grid{}, invalid
	}
	var order string
	switch name {
	case "raw", "curated", "quarantine", "curves":
		return d.filePage(ctx, name, run, offset)
	case payments:
		return d.clickhouse(ctx, run, offset)
	case "public.cp_runs":
		order = "updated_at DESC,id"
	case "public.cp_batches":
		order = "run_id,seq,id"
	case "public.cp_tasks":
		order = "run_id,id"
	case "public.cp_accepted_attempts":
		order = "run_id,batch_id,task_id"
	case "public.cp_reports":
		order = "run_id"
	case "public.cp_report_imports":
		order = "run_id,revision"
	case "public.zimmes_schema_migrations":
		order = "version"
		run = ""
	case "worker_results.accepted_cashflow":
		order = "run_id,batch_id,task_id,deal_id,flow_seq"
	case "worker_results.accepted_pv":
		order = "run_id,batch_id,task_id,deal_id,flow_seq,scenario_code"
	}
	args := []any{offset}
	query := "SELECT * FROM " + name
	if run != "" {
		if name == "public.cp_runs" {
			query += " WHERE id=$2"
		} else {
			query += " WHERE run_id=$2"
		}
		args = append(args, run)
	}
	g, err := d.query(ctx, query+" ORDER BY "+order+" LIMIT 51 OFFSET $1", args...)
	return g.page(), err
}

func (d *dashboard) clickhouse(ctx context.Context, run string, offset int) (grid, error) {
	generations, err := d.query(ctx, "SELECT generation,run_id FROM cp_report_imports WHERE status='active' AND ($1='' OR run_id::text=$1)", run)
	if err != nil {
		return grid{}, err
	}
	owners := map[string]any{}
	ids := []string{}
	for _, row := range generations.Rows {
		id, err := uuid.Parse(fmt.Sprint(row[0]))
		if err != nil {
			return grid{}, err
		}
		owners[id.String()] = row[1]
		ids = append(ids, "'"+id.String()+"'")
	}
	where := "0"
	if len(ids) > 0 {
		where = "generation IN (" + strings.Join(ids, ",") + ")"
	}
	query := fmt.Sprintf("SELECT * FROM default.report_payments WHERE %s ORDER BY generation,ordinal LIMIT 51 OFFSET %d SETTINGS max_execution_time=10 FORMAT JSONCompact", where, offset)
	req, err := http.NewRequestWithContext(ctx, "POST", "http://clickhouse:8123/", strings.NewReader(query))
	if err != nil {
		return grid{}, err
	}
	req.Header.Set("X-ClickHouse-User", "reporter")
	req.Header.Set("X-ClickHouse-Key", os.Getenv("REPORT_CH_PASSWORD"))
	client := http.Client{Timeout: 15 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	res, err := client.Do(req)
	if err != nil {
		return grid{}, err
	}
	defer res.Body.Close()
	if res.StatusCode != 200 {
		return grid{}, fmt.Errorf("clickhouse %s", res.Status)
	}
	var result struct {
		Meta []struct{ Name string }
		Data [][]any
	}
	dec := json.NewDecoder(res.Body)
	dec.UseNumber()
	if err := dec.Decode(&result); err != nil {
		return grid{}, err
	}
	g := grid{Rows: result.Data}
	for _, col := range result.Meta {
		g.Columns = append(g.Columns, col.Name)
	}
	if run == "" && len(g.Rows) > 0 {
		g.Columns = append([]string{"run_id"}, g.Columns...)
		for i, row := range g.Rows {
			g.Rows[i] = append([]any{owners[fmt.Sprint(row[0])]}, row...)
		}
	}
	return g.page(), nil
}
