package main

import (
	"bytes"
	"context"
	"encoding/csv"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mime"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/minio/minio-go/v7"
)

const maxFile = 25 << 20

var sizeError = errors.New("Выберите непустой файл до 25 МиБ.")

func snapshot(profile string) string {
	return "ui-" + profile + "-" + strings.ReplaceAll(uuid.NewString(), "-", "")
}

func (d *dashboard) generate(r *http.Request) (int, any, error) {
	var in struct {
		Profile string
		Deals   int64
	}
	media, _, _ := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if media != "application/json" || r.ContentLength <= 0 || r.ContentLength > 2048 {
		return 400, nil, invalid
	}
	b, err := io.ReadAll(io.LimitReader(r.Body, 2049))
	if err != nil || len(b) > 2048 || json.Unmarshal(b, &in) != nil || cost[in.Profile] == 0 || in.Deals < 1 || in.Deals > maxDeals {
		return 400, nil, invalid
	}
	free, err := freeSpace()
	if err != nil {
		return 0, nil, err
	}
	if free < reserve+in.Deals*cost[in.Profile] {
		return 507, nil, errors.New("Недостаточно места для портфеля и отчёта.")
	}
	id := snapshot(in.Profile)
	template, err := os.ReadFile("profiles/" + in.Profile + ".yml")
	if err != nil {
		return 0, nil, err
	}
	config := strings.NewReplacer("@DATE@", d.date, "@SNAPSHOT@", id, "@DEALS@", strconv.FormatInt(in.Deals, 10)).Replace(string(template))
	tmp, err := os.MkdirTemp("", "portfolio-")
	if err != nil {
		return 0, nil, err
	}
	defer os.RemoveAll(tmp)
	if err = os.WriteFile(filepath.Join(tmp, "portfolio.yml"), []byte(config), 0600); err != nil {
		return 0, nil, err
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(r.Context()), 3500*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "/usr/local/bin/deals-generator", "-config", "portfolio.yml")
	cmd.Dir = tmp
	cmd.Env = []string{}
	for _, v := range os.Environ() {
		if strings.HasPrefix(v, "S3_") || strings.HasPrefix(v, "GENERATOR_") {
			cmd.Env = append(cmd.Env, v)
		}
	}
	cmd.Stderr = os.Stderr
	if err = cmd.Run(); err != nil {
		return 0, nil, err
	}
	return 202, object{"snapshot": id}, nil
}

func (d *dashboard) upload(w http.ResponseWriter, r *http.Request) (int, any, error) {
	media, _, _ := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if media != "multipart/form-data" {
		return 415, nil, errors.New("Выберите файл CSV.")
	}
	if r.ContentLength <= 0 || r.ContentLength > maxFile+65536 {
		return 413, nil, sizeError
	}
	r.Body = http.MaxBytesReader(w, r.Body, maxFile+65536)
	reader, err := r.MultipartReader()
	if err != nil {
		return 400, nil, invalid
	}
	fields := map[string]string{}
	var file []byte
	for {
		part, e := reader.NextPart()
		if e == io.EOF {
			break
		}
		if e != nil {
			return 400, nil, invalid
		}
		name := part.FormName()
		if _, ok := fields[name]; ok || strings.HasPrefix(strings.ToLower(part.Header.Get("Content-Type")), "multipart/") {
			return 400, nil, invalid
		}
		fields[name] = ""
		switch name {
		case "file":
			if !strings.HasSuffix(strings.ToLower(part.FileName()), ".csv") {
				return 400, nil, invalid
			}
			file, e = io.ReadAll(io.LimitReader(part, maxFile+1))
			if e != nil {
				return 400, nil, invalid
			}
			if len(file) == 0 || len(file) > maxFile {
				return 413, nil, sizeError
			}
		case "run_name", "profile":
			data, e := io.ReadAll(io.LimitReader(part, 65537))
			v := strings.TrimSpace(string(data))
			if e != nil || len(data) > 65536 || !utf8.Valid(data) || strings.ContainsRune(v, 0) || utf8.RuneCountInString(v) > 128 {
				return 400, nil, invalid
			}
			fields[name] = v
		default:
			return 400, nil, invalid
		}
	}
	if file == nil {
		return 400, nil, invalid
	}
	data, count, err := normalize(file)
	if err != nil {
		return 400, nil, err
	}
	id := snapshot("csv-latest")
	key := "source=generator/ingest_date=" + d.date + "/snapshot_id=" + id + "/portfolio.csv"
	_, err = d.s3.PutObject(r.Context(), "raw", key, bytes.NewReader(data), int64(len(data)), minio.PutObjectOptions{ContentType: "text/csv"})
	if err != nil {
		return 0, nil, err
	}
	name := fields["run_name"]
	if name == "" {
		name = id
	}
	run := uuid.NewSHA1(uuid.NameSpaceURL, []byte("control-plane/snapshot/"+id))
	return 202, object{"run_id": run.String(), "run_name": name, "profile": fields["profile"], "status": "pending", "deals_count_estimate": count, "message": "Файл принят."}, nil
}

func normalize(data []byte) ([]byte, int, error) {
	if !utf8.Valid(data) {
		return nil, 0, errors.New("Сохраните CSV в кодировке UTF-8.")
	}
	if bytes.IndexByte(data, 0) >= 0 || len(bytes.TrimSpace(data)) == 0 {
		return nil, 0, errors.New("Нужен непустой текстовый CSV.")
	}
	data = bytes.TrimPrefix(data, []byte("\xef\xbb\xbf"))
	first, _, _ := bytes.Cut(data, []byte("\n"))
	r := csv.NewReader(bytes.NewReader(data))
	if bytes.Count(first, []byte(";")) >= bytes.Count(first, []byte(",")) {
		r.Comma = ';'
	}
	header, err := r.Read()
	if err != nil {
		return nil, 0, invalid
	}
	for i, s := range header {
		header[i] = strings.TrimSpace(s)
		if slices.Contains(header[:i], header[i]) {
			return nil, 0, errors.New("Названия колонок не должны повторяться.")
		}
	}
	var missing []string
	for _, s := range strings.Fields("report_dttm deal_id discriminator current_principal_amt maturity_dttm rate_type_cd interest_rate day_convention_cd") {
		if !slices.Contains(header, s) {
			missing = append(missing, s)
		}
	}
	if len(missing) > 0 {
		return nil, 0, errors.New("Не хватает колонок: " + strings.Join(missing, ", "))
	}
	dt, key := slices.Index(header, "report_dttm"), slices.Index(header, "deal_id")
	var dates []string
	seen := map[uint64]bool{}
	var out bytes.Buffer
	writer := csv.NewWriter(&out)
	writer.Comma = ';'
	writer.UseCRLF = true
	if err = writer.Write(header); err != nil {
		return nil, 0, err
	}
	r.ReuseRecord = true
	for {
		row, err := r.Read()
		if err == io.EOF {
			break
		}
		if err != nil {
			return nil, 0, fmt.Errorf("Проверьте поля и кавычки CSV: %w", err)
		}
		line, _ := r.FieldPos(0)
		if dates == nil {
			for _, layout := range []string{time.DateOnly, "02.01.2006", "02/01/2006"} {
				if day, e := time.Parse(layout, strings.TrimSpace(row[dt])); e == nil {
					dates = []string{day.Format(time.DateOnly), day.Format("02.01.2006"), day.Format("02/01/2006")}
					break
				}
			}
		}
		if !slices.Contains(dates, strings.TrimSpace(row[dt])) {
			return nil, 0, fmt.Errorf("Строка %d. Укажите корректную дату отчёта, единую для всех сделок.", line)
		}
		value := strings.TrimSpace(row[key])
		id, e := strconv.ParseUint(value, 10, 63)
		if e != nil || len(value) > 19 {
			return nil, 0, fmt.Errorf("Строка %d. Проверьте номер сделки.", line)
		}
		if seen[id] {
			return nil, 0, fmt.Errorf("Строка %d. Повторяется номер сделки %s", line, value)
		}
		seen[id] = true
		if err = writer.Write(row); err != nil {
			return nil, 0, err
		}
	}
	if len(seen) == 0 {
		return nil, 0, errors.New("После заголовка нужна хотя бы одна сделка.")
	}
	writer.Flush()
	return out.Bytes(), len(seen), writer.Error()
}
