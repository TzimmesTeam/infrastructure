package main

import (
	"bufio"
	"context"
	"database/sql"
	"encoding/csv"
	"errors"
	"fmt"
	"io"
	"strconv"
	"strings"

	"github.com/minio/minio-go/v7"
	"github.com/parquet-go/parquet-go"
)

func (d *dashboard) open(ctx context.Context, name, run string) (*minio.Object, int64, error) {
	if run == "" {
		return nil, 0, invalid
	}
	var prepared, curves sql.NullString
	err := d.db.QueryRowContext(ctx, "SELECT body->>'prepared_uri',body->>'curves_uri' FROM cp_runs WHERE id=$1", run).Scan(&prepared, &curves)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, 0, invalid
	}
	if err != nil {
		return nil, 0, err
	}
	uri := prepared.String
	bucket := name
	if name == "curves" {
		uri = curves.String
		bucket = "curated"
	}
	key, ok := strings.CutPrefix(uri, "s3://curated/")
	if !ok || key == "" {
		return nil, 0, nil
	}
	if name == "raw" {
		key = key[:strings.LastIndex(key, "/")+1] + "portfolio.csv"
	}
	obj, err := d.s3.GetObject(ctx, bucket, key, minio.GetObjectOptions{})
	if err != nil {
		return nil, 0, err
	}
	stat, err := obj.Stat()
	if err != nil {
		obj.Close()
		if minio.ToErrorResponse(err).Code == "NoSuchKey" {
			return nil, 0, nil
		}
		return nil, 0, err
	}
	return obj, stat.Size, nil
}

func (d *dashboard) filePage(ctx context.Context, name, run string, offset int) (grid, error) {
	obj, size, err := d.open(ctx, name, run)
	if obj == nil {
		return grid{Columns: []string{}, Rows: [][]any{}}, err
	}
	defer obj.Close()
	if name == "raw" {
		return rawPage(obj, offset)
	}
	file, err := parquet.OpenFile(obj, size, parquet.SkipPageIndex(true), parquet.SkipBloomFilters(true))
	if err != nil {
		return grid{}, err
	}
	return parquetPage(file, offset)
}

func rawPage(src io.Reader, offset int) (grid, error) {
	buf := bufio.NewReader(src)
	first, err := buf.ReadString('\n')
	if err != nil && err != io.EOF {
		return grid{}, err
	}
	first = strings.TrimPrefix(first, "\ufeff")
	r := csv.NewReader(io.MultiReader(strings.NewReader(first), buf))
	for _, sep := range ";\t|" {
		if strings.Count(first, string(sep)) > strings.Count(first, string(r.Comma)) {
			r.Comma = sep
		}
	}
	g := grid{Rows: [][]any{}}
	g.Columns, err = r.Read()
	if err != nil {
		return g, err
	}
	for i := 0; len(g.Rows) <= pageSize; i++ {
		row, err := r.Read()
		if err == io.EOF {
			break
		}
		if err != nil {
			return g, err
		}
		if i < offset {
			continue
		}
		values := make([]any, len(row))
		for j, s := range row {
			values[j] = s
		}
		g.Rows = append(g.Rows, values)
	}
	return g.page(), nil
}

func parquetPage(file *parquet.File, offset int) (grid, error) {
	g := grid{Rows: [][]any{}}
	fields := file.Schema().Fields()
	for _, field := range fields {
		g.Columns = append(g.Columns, field.Name())
	}
	if int64(offset) >= file.NumRows() {
		return g, nil
	}
	r := parquet.NewGenericReader[any](file)
	defer r.Close()
	if err := r.SeekToRow(int64(offset)); err != nil {
		return g, err
	}
	records := make([]any, pageSize+1)
	for len(g.Rows) <= pageSize {
		n, err := r.Read(records[len(g.Rows):])
		for _, v := range records[len(g.Rows) : len(g.Rows)+n] {
			m := v.(map[string]any)
			row := make([]any, len(fields))
			for i, f := range fields {
				row[i] = m[f.Name()]
				if x, ok := row[i].(float32); ok {
					row[i] = float64(x)
				}
			}
			g.Rows = append(g.Rows, row)
		}
		if err == io.EOF {
			break
		}
		if err != nil {
			return g, err
		}
	}
	return g.page(), nil
}

type card struct {
	ID            *int64   `parquet:"deal_id,optional" json:"deal_id,string"`
	Discriminator *int32   `parquet:"discriminator,optional" json:"discriminator"`
	Product       *string  `parquet:"product,optional" json:"product"`
	Currency      *int32   `parquet:"currency_id,optional" json:"currency_id"`
	Principal     *float64 `parquet:"current_principal_amt,optional" json:"current_principal_amt"`
	Start         *int64   `parquet:"deal_dttm,optional" json:"deal_dttm"`
	End           *int64   `parquet:"maturity_dttm,optional" json:"maturity_dttm"`
	RateType      *int32   `parquet:"rate_type_cd,optional" json:"rate_type_cd"`
	Interest      *float64 `parquet:"interest_rate,optional" json:"interest_rate"`
	Subsidy       *int32   `parquet:"sub_rate_type_cd,optional" json:"sub_rate_type_cd"`
}

func (d *dashboard) cards(ctx context.Context, run, ids string) (object, error) {
	wanted := map[string]uint64{}
	for _, id := range strings.Split(ids, ",") {
		n, err := strconv.ParseUint(id, 10, 64)
		if err != nil || len(id) > 20 {
			return nil, invalid
		}
		wanted[id] = n
	}
	if len(wanted) > pageSize || run == "" {
		return nil, invalid
	}
	obj, size, err := d.open(ctx, "curated", run)
	if errors.Is(err, invalid) {
		return object{}, nil
	}
	if obj == nil {
		return object{}, err
	}
	defer obj.Close()
	file, err := parquet.OpenFile(obj, size, parquet.SkipPageIndex(true), parquet.SkipBloomFilters(true))
	if err != nil {
		return nil, err
	}
	return lookup(file, wanted)
}

func lookup(file *parquet.File, wanted map[string]uint64) (object, error) {
	result := object{}
	col, ok := file.Schema().Lookup("deal_id")
	if !ok {
		return nil, fmt.Errorf("missing deal_id")
	}
	for _, group := range file.RowGroups() {
		if len(wanted) == 0 {
			break
		}
		chunk := group.ColumnChunks()[col.ColumnIndex].(*parquet.FileColumnChunk)
		if lo, hi, ok := chunk.Bounds(); ok && lo.Kind() == parquet.Int64 {
			match := false
			for _, id := range wanted {
				if int64(id) >= lo.Int64() && int64(id) <= hi.Int64() {
					match = true
					break
				}
			}
			if !match {
				continue
			}
		}
		if err := readCards(group, wanted, result); err != nil {
			return nil, err
		}
	}
	return result, nil
}

func readCards(group parquet.RowGroup, wanted map[string]uint64, result object) error {
	reader := parquet.NewGenericRowGroupReader[card](group)
	defer reader.Close()
	batch := make([]card, 256)
	for len(wanted) > 0 {
		n, err := reader.Read(batch)
		for i, c := range batch[:n] {
			if c.ID == nil {
				continue
			}
			key := strconv.FormatInt(*c.ID, 10)
			if _, ok := wanted[key]; ok {
				result[key] = c
				// The reader reuses pointer fields on its next Read.
				batch[i] = card{}
				delete(wanted, key)
			}
		}
		if err == io.EOF {
			break
		}
		if err != nil {
			return err
		}
	}
	return nil
}
