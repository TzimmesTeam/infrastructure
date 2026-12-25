package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/parquet-go/parquet-go"
)

func TestNormalize(t *testing.T) {
	const header = "report_dttm,deal_id,discriminator,current_principal_amt,maturity_dttm,rate_type_cd,interest_rate,day_convention_cd\n"
	const row = "24.12.2026,42,SIMPLE,100,2027,1,1,1\n"
	data, n, err := normalize([]byte("\ufeff" + header + row))
	if err != nil || n != 1 || !bytes.Contains(data, []byte("24.12.2026;42;")) {
		t.Fatal(n, err)
	}
	old, count, err := normalize([]byte(header + "2022-08-31,1,SIMPLE,100,2027,1,1,1\n31/08/2022,2,SIMPLE,100,2027,1,1,1\n"))
	if err != nil || count != 2 || !bytes.Contains(old, []byte("2022-08-31;1;")) {
		t.Fatal(count, err, string(old))
	}
	for _, bad := range []string{header, header + row + row, header + strings.Replace(row, "42", "9223372036854775808", 1), header + strings.Replace(row, "24.12", "31.02", 1), header + row + "2025-12-24,43,SIMPLE,100,2027,1,1,1\n", header + "a,b", header + row + "\x00"} {
		if _, _, e := normalize([]byte(bad)); e == nil {
			t.Errorf("accepted %q", bad)
		}
	}
}

func TestRejectBeforeIO(t *testing.T) {
	d := &dashboard{}
	for _, tc := range []struct {
		method, path, origin string
		status               int
	}{
		{"POST", "/dashboard/generate", "https://example.com", 403},
		{"POST", "/dashboard/generate", "https://curves-dev.faberge-eggs.ru", 400},
		{"POST", uploadPath, "https://curves-dev.faberge-eggs.ru", 415},
		{"GET", "/dashboard/table?name=pg_authid", "", 400},
		{"GET", "/dashboard/table?name=curated&offset=-1", "", 400},
		{"GET", "/dashboard/deals?ids=1&run=bad", "", 400},
	} {
		r := httptest.NewRequest(tc.method, tc.path, strings.NewReader(`{"profile":"../a","deals":1}`))
		r.Header.Set("Origin", tc.origin)
		r.Header.Set("Content-Type", "application/json")
		w := httptest.NewRecorder()
		d.ServeHTTP(w, r)
		if w.Code != tc.status || !json.Valid(w.Body.Bytes()) {
			t.Fatal(tc, w.Code, w.Body.String())
		}
	}
}

func TestParquetPageAndCard(t *testing.T) {
	type deal struct {
		ID       *int64  `parquet:"deal_id,optional"`
		Payments []int64 `parquet:"payments"`
		Product  *string `parquet:"product,optional"`
	}
	rows := make([]deal, 650)
	for i := range rows {
		id := int64(i)
		product := fmt.Sprint("prod", i)
		rows[i] = deal{&id, []int64{1, 2}, &product}
	}
	var b bytes.Buffer
	if err := parquet.Write(&b, rows, parquet.MaxRowsPerRowGroup(320)); err != nil {
		t.Fatal(err)
	}
	f, err := parquet.OpenFile(bytes.NewReader(b.Bytes()), int64(b.Len()))
	if err != nil {
		t.Fatal(err)
	}
	page, err := parquetPage(f, 3)
	if err != nil || !page.More || len(page.Rows) != 50 || page.Rows[0][2] != "prod3" {
		t.Fatal(err, page.Rows[0])
	}
	found, err := lookup(f, map[string]uint64{"645": 645, "1": 1})
	if err != nil || len(found) != 2 {
		t.Fatal(found, err)
	}
	for id, v := range found {
		c := v.(card)
		if *c.Product != "prod"+id {
			t.Fatal(c)
		}
	}
}
