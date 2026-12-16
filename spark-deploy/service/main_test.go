package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
)

func change(prev string, c config) string {
	b, _ := json.Marshal(map[string]any{"expected": prev, "revision": c.revision(), "config": c})
	return string(b)
}

func exercise(t *testing.T, url, op, data string, out any) {
	t.Helper()
	var buf bytes.Buffer
	if err := run(url, op, strings.NewReader(data), &buf); err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(buf.Bytes(), out); err != nil {
		t.Fatal(err)
	}
}

func TestRolloutAndRollback(t *testing.T) {
	server := httptest.NewServer(service())
	defer server.Close()
	var got snapshot
	exercise(t, server.URL, "inspect", "", &got)
	if got.Revision != "empty" || got.Config != nil {
		t.Fatal("unexpected initial state", got)
	}
	bad := config{20, 16, 10, true}
	if bad.revision() != "ad32197e86226ce37951274b78195db7c68cda4d07d61906518079f0e2e33741" {
		t.Fatal("digest disagrees with the independent Python fixture")
	}
	base := config{0, 8, 0, false}
	for _, tc := range []struct {
		cfg    config
		errors int
	}{
		{base, 0},
		{bad, 2},
		{base, 0},
		{config{0, 16, 10, true}, 0},
		{config{0, 16, 50, true}, 0},
		{config{0, 64, 100, true}, 0},
		{config{20, 1, 100, false}, 20},
	} {
		data := change(got.Revision, tc.cfg)
		for i := 0; i < 2; i++ {
			exercise(t, server.URL, "apply", data, &got)
			if got.Revision != tc.cfg.revision() || got.Config == nil || *got.Config != tc.cfg {
				t.Fatal("apply or exact replay failed", got)
			}
		}
		var r result
		exercise(t, server.URL, "probe", fmt.Sprintf(`{"revision":%q}`, got.Revision), &r)
		if r.Revision != got.Revision || r.Requests != 100 || r.Exposed != tc.cfg.Percent ||
			r.Errors != tc.errors || r.Mismatches != 0 || r.P95MS <= 0 {
			t.Fatalf("unexpected probe for %+v: %+v", tc.cfg, r)
		}
	}
}

func TestRejectBadChangeAndStaleProbe(t *testing.T) {
	server := httptest.NewServer(service())
	defer server.Close()
	c := config{0, 8, 0, false}
	good := change("empty", c)
	var got snapshot
	exercise(t, server.URL, "apply", good, &got)
	for _, data := range []string{
		"{}", "null", good + "{}", strings.Repeat(" ", limit) + good,
		strings.Replace(good, `"percent":0`, `"percent":null`, 1),
		strings.Replace(good, `"prefix_cache":false`, `"prefix_cache":0`, 1),
		strings.Replace(good, `"fault_pct":0,`, "", 1),
		strings.Replace(good, `"percent":0`, `"percent":0,"percent":0`, 1),
		strings.Replace(good, `"percent":0`, `"Percent":0`, 1),
		strings.Replace(good, "empty", "abc", 1),
		strings.Replace(good, c.revision(), strings.Repeat("0", 64), 1),
		strings.Replace(good, "{", `{"extra":true,`, 1),
		change(got.Revision, config{1, 8, 10, true}),
		change(got.Revision, config{0, 0, 10, true}),
		change(got.Revision, config{0, 65, 10, true}),
		change(got.Revision, config{0, 8, -1, true}),
		change(got.Revision, config{0, 8, 101, true}),
		change("empty", config{0, 8, 100, true}),
	} {
		var buf bytes.Buffer
		if err := run(server.URL, "apply", strings.NewReader(data), &buf); err == nil || buf.Len() > 0 {
			t.Fatalf("accepted malformed or stale write: %q", data)
		}
	}
	for _, data := range []string{`{"revision":"empty"}`, "{}", "invalid"} {
		if err := run(server.URL, "probe", strings.NewReader(data), &bytes.Buffer{}); err == nil {
			t.Fatal("unexpected probe success")
		}
	}
	exercise(t, server.URL, "inspect", "", &got)
	if got.Revision != c.revision() || got.Config == nil || *got.Config != c {
		t.Fatal("bad change mutated the active revision")
	}
}

func TestConcurrentWriters(t *testing.T) {
	server := httptest.NewServer(service())
	defer server.Close()
	var wg sync.WaitGroup
	success := make(chan string, 16)
	for i := 1; i <= cap(success); i++ {
		wg.Add(1)
		go func(batch int) {
			defer wg.Done()
			c := config{0, batch, 10, true}
			var buf bytes.Buffer
			if err := run(server.URL, "apply", strings.NewReader(change("empty", c)), &buf); err == nil {
				success <- c.revision()
			}
		}(i)
	}
	wg.Wait()
	if len(success) != 1 {
		t.Fatal("expected exactly one successful writer", len(success))
	}
	var got snapshot
	exercise(t, server.URL, "inspect", "", &got)
	if got.Revision != <-success {
		t.Fatal("successful write did not remain active")
	}
}

func TestProbeDetectsRoutingMistakes(t *testing.T) {
	h := service()
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/route/0" {
			respond(w, http.StatusOK, decision{ID: 0, Revision: r.Header.Get("X-Revision"), MaxBatch: 8})
			return
		}
		h.ServeHTTP(w, r)
	}))
	defer s.Close()
	var state snapshot
	exercise(t, s.URL, "apply", change("empty", config{0, 9, 10, true}), &state)
	var got result
	exercise(t, s.URL, "probe", fmt.Sprintf(`{"revision":%q}`, state.Revision), &got)
	if got.Mismatches != 1 || got.Errors != 0 || got.Exposed != 9 {
		t.Fatalf("missed misrouted request: %+v", got)
	}
}
