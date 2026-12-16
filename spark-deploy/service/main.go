// Command route runs a lab-only inference routing service and its loopback client.
// Requests exercise real HTTP and flag selection. No model runs inside the image.
package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"sort"
	"strconv"
	"sync"
	"time"
)

const (
	address = "127.0.0.1:8080"
	limit   = 4096
)

// Field order is part of the wire protocol. Hash compact, key-sorted JSON.
type config struct {
	FaultPct    int  `json:"fault_pct"`
	MaxBatch    int  `json:"max_batch"`
	Percent     int  `json:"percent"`
	PrefixCache bool `json:"prefix_cache"`
}

func (c config) revision() string {
	body, _ := json.Marshal(c)
	return fmt.Sprintf("%x", sha256.Sum256(body))
}

type snapshot struct {
	Revision string  `json:"revision"`
	Config   *config `json:"config"`
}

type decision struct {
	ID          int    `json:"id"`
	Revision    string `json:"revision"`
	Exposed     bool   `json:"exposed"`
	MaxBatch    int    `json:"max_batch"`
	PrefixCache bool   `json:"prefix_cache"`
}

type result struct {
	Revision   string  `json:"revision"`
	Requests   int     `json:"requests"`
	Errors     int     `json:"errors"`
	Exposed    int     `json:"exposed"`
	P95MS      float64 `json:"p95_ms"`
	Mismatches int     `json:"mismatches"`
}

func readBody(r io.Reader) ([]byte, error) {
	b, err := io.ReadAll(io.LimitReader(r, limit+1))
	if err != nil || len(b) > limit {
		return nil, errors.New("invalid or oversized body")
	}
	return b, nil
}

// Decode a single exact object. Every key must be present once, even when
// its valid value is false or zero. Each caller supplies a fresh field map.
func unpack(body []byte, fields map[string]any) error {
	d := json.NewDecoder(bytes.NewReader(body))
	if t, err := d.Token(); err != nil || t != json.Delim('{') {
		return errors.New("expected JSON object")
	}
	for d.More() {
		k, err := d.Token()
		name, ok := k.(string)
		dst := fields[name]
		var raw json.RawMessage
		if err != nil || !ok || dst == nil || d.Decode(&raw) != nil ||
			string(raw) == "null" || json.Unmarshal(raw, dst) != nil {
			return errors.New("unknown, repeated or invalid field")
		}
		delete(fields, name)
	}
	if t, err := d.Token(); err != nil || t != json.Delim('}') || len(fields) != 0 {
		return errors.New("incomplete object")
	}
	if _, err := d.Token(); err != io.EOF {
		return errors.New("trailing data")
	}
	return nil
}

func parseChange(b []byte) (string, snapshot, error) {
	var expected, rev string
	var raw json.RawMessage
	var c config
	err := unpack(b, map[string]any{"expected": &expected, "revision": &rev, "config": &raw})
	if err == nil {
		err = unpack(raw, map[string]any{
			"fault_pct": &c.FaultPct, "max_batch": &c.MaxBatch,
			"percent": &c.Percent, "prefix_cache": &c.PrefixCache,
		})
	}
	if err != nil {
		return "", snapshot{}, err
	}
	if _, err := hex.DecodeString(expected); expected != "empty" && (err != nil || len(expected) != 64) {
		return "", snapshot{}, errors.New("invalid predecessor")
	}
	if c.MaxBatch < 1 || c.MaxBatch > 64 || c.Percent < 0 || c.Percent > 100 ||
		(c.FaultPct != 0 && c.FaultPct != 20) || c.revision() != rev {
		return "", snapshot{}, errors.New("invalid config or revision digest")
	}
	return expected, snapshot{rev, &c}, nil
}

func respond(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func service() http.Handler {
	var mu sync.Mutex
	current := snapshot{Revision: "empty"}
	get := func() snapshot {
		mu.Lock()
		defer mu.Unlock()
		return current // Config is immutable after validation.
	}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /inspect", func(w http.ResponseWriter, r *http.Request) {
		respond(w, http.StatusOK, get())
	})
	mux.HandleFunc("POST /apply", func(w http.ResponseWriter, r *http.Request) {
		b, err := readBody(r.Body)
		if err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		expected, next, err := parseChange(b)
		if err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		mu.Lock()
		// A lost acknowledgement is safe to retry. A different current
		// revision cannot be overwritten by a stale controller.
		ok := current.Revision == expected || current.Revision == next.Revision
		if ok {
			current = next
		}
		mu.Unlock()
		if !ok {
			http.Error(w, "predecessor conflict", http.StatusConflict)
			return
		}
		respond(w, http.StatusOK, next)
	})
	mux.HandleFunc("GET /route/{id}", func(w http.ResponseWriter, r *http.Request) {
		id, err := strconv.Atoi(r.PathValue("id"))
		if err != nil || id < 0 || id >= 100 {
			http.Error(w, "request ID outside cohort", http.StatusBadRequest)
			return
		}
		s := get()
		if s.Config == nil || r.Header.Get("X-Revision") != s.Revision {
			http.Error(w, "inactive revision", http.StatusConflict)
			return
		}
		d := decision{ID: id, Revision: s.Revision, MaxBatch: 8}
		status := http.StatusOK
		if id < s.Config.Percent {
			d.Exposed = true
			d.MaxBatch, d.PrefixCache = s.Config.MaxBatch, s.Config.PrefixCache
			if s.Config.FaultPct == 20 && id%5 == 0 {
				status = http.StatusServiceUnavailable
			}
		}
		respond(w, status, d)
	})
	return mux
}

type client struct {
	base string
	http *http.Client
}

func (c client) call(path, revision string, data []byte, out any) (int, error) {
	method := http.MethodGet
	if data != nil {
		method = http.MethodPost
	}
	req, err := http.NewRequest(method, c.base+path, bytes.NewReader(data))
	if err != nil {
		return 0, err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-Revision", revision)
	resp, err := c.http.Do(req)
	if err != nil {
		return 0, err
	}
	defer resp.Body.Close()
	b, err := readBody(resp.Body)
	if err != nil {
		return 0, err
	}
	code := resp.StatusCode
	if code != http.StatusOK && !(code == http.StatusServiceUnavailable && revision != "") {
		return code, fmt.Errorf("%s: %s: %s", path, resp.Status, bytes.TrimSpace(b))
	}
	return code, json.Unmarshal(b, out)
}

func (c client) probe(rev string) (result, error) {
	var s snapshot
	if _, err := c.call("/inspect", "", nil, &s); err != nil {
		return result{}, err
	}
	if s.Config == nil || rev != s.Revision || rev != s.Config.revision() {
		return result{}, errors.New("requested revision is not active")
	}
	out := result{Revision: rev, Requests: 100}
	samples := make([]time.Duration, out.Requests)
	for i := range samples {
		var d decision
		start := time.Now()
		status, err := c.call("/route/"+strconv.Itoa(i), rev, nil, &d)
		samples[i] = time.Since(start)
		if err != nil {
			return result{}, err
		}
		if status != http.StatusOK {
			out.Errors++
		}
		if d.Exposed {
			out.Exposed++
		}
		enabled := i < s.Config.Percent
		batch := 8
		if enabled {
			batch = s.Config.MaxBatch
		}
		if d.ID != i || d.Revision != rev || d.Exposed != enabled ||
			d.MaxBatch != batch || d.PrefixCache != (enabled && s.Config.PrefixCache) {
			out.Mismatches++
		}
	}
	sort.Slice(samples, func(i, j int) bool { return samples[i] < samples[j] })
	out.P95MS = float64(samples[94]) / float64(time.Millisecond)
	return out, nil
}

func run(base, op string, input io.Reader, output io.Writer) error {
	c := client{base, &http.Client{
		Timeout:       3 * time.Second,
		Transport:     &http.Transport{Proxy: nil},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}
	defer c.http.CloseIdleConnections()
	var s snapshot
	var body []byte
	var err error
	if op == "apply" || op == "probe" {
		body, err = readBody(input)
		if err != nil {
			return err
		}
	}
	switch op {
	case "apply", "inspect":
		if _, err := c.call("/"+op, "", body, &s); err != nil {
			return err
		}
		return json.NewEncoder(output).Encode(s)
	case "probe":
		var rev string
		if err := unpack(body, map[string]any{"revision": &rev}); err != nil {
			return err
		}
		r, err := c.probe(rev)
		if err != nil {
			return err
		}
		return json.NewEncoder(output).Encode(r)
	default:
		return errors.New("expected serve, inspect, apply or probe")
	}
}

func main() {
	if len(os.Args) != 2 {
		fmt.Fprintln(os.Stderr, "usage: /route serve|inspect|apply|probe")
		os.Exit(2)
	}
	var err error
	if os.Args[1] == "serve" {
		server := &http.Server{
			Addr: address, Handler: service(), ReadTimeout: 5 * time.Second,
			WriteTimeout: 5 * time.Second, IdleTimeout: 15 * time.Second, MaxHeaderBytes: 8192,
		}
		err = server.ListenAndServe()
	} else {
		err = run("http://"+address, os.Args[1], os.Stdin, os.Stdout)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
