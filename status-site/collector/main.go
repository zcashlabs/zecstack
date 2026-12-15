// fastz-status-collector probes the public wallet endpoints from outside and
// writes status.json and history.json for the static status page.
//
// It uses only the Go standard library. gRPC unary calls are plain HTTP/2
// POST requests with a 5-byte frame header; the two replies that it reads
// (LightdInfo, BlockID) are decoded by a small protobuf reader.
package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httptrace"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"
)

const (
	statusSchema  = "fastz-status/1"
	historySchema = "fastz-status-history/1"
	insideSchema  = "fastz-inside/1"
	userAgent     = "fastz-status-collector/1"
)

// ---- Configuration ----

type Config struct {
	IntervalSeconds int        `json:"interval_seconds"`
	HistoryDays     int        `json:"history_days"`
	GRPCService     string     `json:"grpc_service"`
	Thresholds      Thresholds `json:"thresholds"`
	Endpoints       []Target   `json:"endpoints"`
	References      []Target   `json:"references"`
	PIR             PIRConfig  `json:"pir"`
}

type Thresholds struct {
	LagBlocks      int64 `json:"lag_blocks"`
	PIRLagBlocks   int64 `json:"pir_lag_blocks"`
	SlowMS         int64 `json:"slow_ms"`
	TimeoutSeconds int   `json:"timeout_seconds"`
	ConfirmSeconds int   `json:"confirm_seconds"` // a problem shows only when it lasts this long
	InsideMaxAgeS  int   `json:"inside_max_age_seconds"`
}

type Target struct {
	ID      string   `json:"id"`
	Kind    string   `json:"kind,omitempty"` // global | area | region
	Host    string   `json:"host"`
	Port    int      `json:"port"`
	Label   string   `json:"label,omitempty"`
	Area    string   `json:"area,omitempty"`
	Members []string `json:"members,omitempty"`
	Lat     *float64 `json:"lat,omitempty"`
	Lon     *float64 `json:"lon,omitempty"`
}

type PIRConfig struct {
	Host       string       `json:"host"`
	Port       int          `json:"port"`
	ServedFrom string       `json:"served_from"`
	Products   []PIRProduct `json:"products"`
}

type PIRProduct struct {
	ID          string `json:"id"`
	Label       string `json:"label"`
	Description string `json:"description"`
	Path        string `json:"path"`
	HeightField string `json:"height_field"` // dotted path in the JSON reply
}

// ---- status.json ----

type Status struct {
	Schema          string     `json:"schema"`
	GeneratedAt     string     `json:"generated_at"`
	IntervalSeconds int        `json:"interval_seconds"`
	ConfirmSeconds  int        `json:"confirm_seconds,omitempty"`
	Mock            bool       `json:"mock,omitempty"`
	Probe           Probe      `json:"probe"`
	Overall         Overall    `json:"overall"`
	Network         Network    `json:"network"`
	Endpoints       []Endpoint `json:"endpoints"`
	PIR             PIR        `json:"pir"`
}

type Probe struct {
	Name     string `json:"name"`
	Location string `json:"location"`
}

type Overall struct {
	Status         string `json:"status"` // operational | degraded | partial_outage | major_outage
	RegionsTotal   int    `json:"regions_total"`
	RegionsServing int    `json:"regions_serving"`
	RegionsLocal   int    `json:"regions_local"` // regions that answer from their own server
}

type Network struct {
	Chain           string      `json:"chain"`
	BestHeight      *int64      `json:"best_height"`      // highest tip of our endpoints
	ReferenceHeight *int64      `json:"reference_height"` // highest tip of the reference servers
	References      []Reference `json:"references"`
}

type Reference struct {
	Name      string `json:"name"`
	OK        bool   `json:"ok"`
	Height    *int64 `json:"height"`
	LatencyMS *int64 `json:"latency_ms"`
	Error     string `json:"error,omitempty"`
}

type Endpoint struct {
	Target
	Status        string  `json:"status"` // operational | degraded | failover | down
	Reason        string  `json:"reason"`
	Pending       string  `json:"pending,omitempty"`  // status of the check, while the problem is shorter than confirm_seconds
	HealthStatus  int     `json:"health_http_status"` // 200 ready, 503 local server not ready, 0 no answer
	GRPCOK        bool    `json:"grpc_ok"`
	Error         string  `json:"error,omitempty"`
	Height        *int64  `json:"height"`
	Hash          string  `json:"hash,omitempty"`
	BehindBest    *int64  `json:"behind_best"`
	BehindNetwork *int64  `json:"behind_network"`
	ConnectMS     *int64  `json:"connect_ms"` // DNS + TCP + TLS
	LatencyMS     *int64  `json:"latency_ms"` // one GetLatestBlock on the open connection
	Version       string  `json:"version,omitempty"`
	Vendor        string  `json:"vendor,omitempty"`
	Node          string  `json:"node,omitempty"`
	RoutedTo      string  `json:"routed_to,omitempty"` // region that answered a load-balanced name
	CheckedAt     string  `json:"checked_at"`
	Inside        *Inside `json:"inside,omitempty"`

	remote, chain string
}

type Inside struct {
	Ready      *bool    `json:"ready,omitempty"`
	Height     *int64   `json:"height,omitempty"`
	Version    string   `json:"version,omitempty"`
	ServingFor []string `json:"serving_for,omitempty"`
	ObservedAt string   `json:"observed_at,omitempty"`
}

type PIR struct {
	Status     string      `json:"status"` // operational | degraded | down
	Host       string      `json:"host"`
	ServedFrom string      `json:"served_from"`
	Products   []PIRStatus `json:"products"`
}

type PIRStatus struct {
	ID            string `json:"id"`
	Label         string `json:"label"`
	Description   string `json:"description"`
	Status        string `json:"status"` // operational | degraded | down
	Reason        string `json:"reason"`
	Pending       string `json:"pending,omitempty"`
	Ready         bool   `json:"ready"`
	HTTPStatus    int    `json:"http_status"`
	Height        *int64 `json:"height"`
	BehindNetwork *int64 `json:"behind_network"`
	LatencyMS     *int64 `json:"latency_ms"`
	CheckedAt     string `json:"checked_at"`
}

// ---- history.json ----

type History struct {
	Schema      string           `json:"schema"`
	GeneratedAt string           `json:"generated_at"`
	Mock        bool             `json:"mock,omitempty"`
	Days        int              `json:"days"`
	Uptime      map[string][]Day `json:"uptime"`
	Incidents   []Incident       `json:"incidents"`
	State       map[string]*Run  `json:"state"`
}

// Day is one UTC day of checks for one component.
type Day struct {
	Date     string `json:"date"`
	Checks   int    `json:"checks"`
	Up       int    `json:"up"`       // wallets got an answer
	Degraded int    `json:"degraded"` // part of up: failover, lag or slow
}

type Incident struct {
	ID         string   `json:"id"`
	Auto       bool     `json:"auto"`
	Kind       string   `json:"kind"`     // outage | failover | degraded | maintenance | notice
	Severity   string   `json:"severity"` // minor | major | maintenance
	Title      string   `json:"title"`
	Affected   []string `json:"affected"`
	StartedAt  string   `json:"started_at"`
	ResolvedAt *string  `json:"resolved_at"`
	Updates    []Update `json:"updates"`
}

type Update struct {
	At   string `json:"at"`
	Text string `json:"text"`
}

// Run is the collector's memory of one component between runs.
type Run struct {
	Bad      int    `json:"bad"` // consecutive checks that were not operational
	BadSince string `json:"bad_since,omitempty"`
	// Checks of a problem that is not confirmed yet. They count as good until it is confirmed.
	PendingDown     int    `json:"pending_down,omitempty"`
	PendingDegraded int    `json:"pending_degraded,omitempty"`
	Incident        string `json:"incident,omitempty"` // open automatic incident
}

// ---- Minimal protobuf reader ----

type pbField struct {
	varint uint64
	bytes  []byte
}

func pbDecode(b []byte) (map[uint64]pbField, error) {
	out := map[uint64]pbField{}
	for len(b) > 0 {
		key, n := binary.Uvarint(b)
		if n <= 0 {
			return nil, errors.New("bad protobuf key")
		}
		b = b[n:]
		switch key & 7 {
		case 0:
			v, n := binary.Uvarint(b)
			if n <= 0 {
				return nil, errors.New("bad protobuf varint")
			}
			b = b[n:]
			out[key>>3] = pbField{varint: v}
		case 2:
			l, n := binary.Uvarint(b)
			if n <= 0 || uint64(len(b)-n) < l {
				return nil, errors.New("bad protobuf length")
			}
			out[key>>3] = pbField{bytes: b[n : n+int(l)]}
			b = b[n+int(l):]
		case 1:
			if len(b) < 8 {
				return nil, errors.New("bad protobuf fixed64")
			}
			b = b[8:]
		case 5:
			if len(b) < 4 {
				return nil, errors.New("bad protobuf fixed32")
			}
			b = b[4:]
		default:
			return nil, errors.New("unsupported protobuf wire type")
		}
	}
	return out, nil
}

// ---- Probes ----

type prober struct {
	service string
	timeout time.Duration
}

// client makes a new connection pool: each target gets a new TLS handshake.
func (p *prober) client() *http.Client {
	return &http.Client{
		Timeout: p.timeout,
		Transport: &http.Transport{
			ForceAttemptHTTP2:   true,
			TLSClientConfig:     &tls.Config{MinVersion: tls.VersionTLS12},
			TLSHandshakeTimeout: p.timeout,
			DialContext:         (&net.Dialer{Timeout: p.timeout}).DialContext,
			Proxy:               http.ProxyFromEnvironment,
		},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
}

func base(t Target) string {
	port := t.Port
	if port == 0 {
		port = 443
	}
	return fmt.Sprintf("https://%s:%d", t.Host, port)
}

// unary does one gRPC call with an empty request message.
func (p *prober) unary(ctx context.Context, c *http.Client, t Target, method string) (map[uint64]pbField, error) {
	url := fmt.Sprintf("%s/%s/%s", base(t), p.service, method)
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, url, bytes.NewReader(make([]byte, 5)))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/grpc")
	req.Header.Set("TE", "trailers")
	req.Header.Set("User-Agent", userAgent)
	resp, err := c.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return nil, err
	}
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("HTTP %d", resp.StatusCode)
	}
	code := resp.Trailer.Get("Grpc-Status")
	if code == "" {
		code = resp.Header.Get("Grpc-Status")
	}
	if code != "0" {
		return nil, fmt.Errorf("gRPC status %q", code)
	}
	if len(body) < 5 || body[0] != 0 || int(binary.BigEndian.Uint32(body[1:5])) != len(body)-5 {
		return nil, errors.New("bad gRPC frame")
	}
	return pbDecode(body[5:])
}

func ms(d time.Duration) *int64 {
	v := d.Milliseconds()
	return &v
}

func short(err error) string {
	s := err.Error()
	// Keep the cause, drop the URL: 'Post "https://…": dial tcp …' -> 'dial tcp …'.
	if i := strings.LastIndex(s, `": `); i >= 0 {
		s = s[i+3:]
	}
	if len(s) > 160 {
		s = s[:160]
	}
	return s
}

func nowUTC() time.Time { return time.Now().UTC().Truncate(time.Second) }

func stamp(t time.Time) string { return t.UTC().Format(time.RFC3339) }

// endpoint probes one wallet endpoint: /health, GetLightdInfo, GetLatestBlock.
func (p *prober) endpoint(t Target) Endpoint {
	e := Endpoint{Target: t, CheckedAt: stamp(nowUTC())}
	c := p.client()
	defer c.CloseIdleConnections()
	ctx, cancel := context.WithTimeout(context.Background(), 3*p.timeout)
	defer cancel()

	// 1. /health on a new connection. This also measures the connect time.
	start := time.Now()
	trace := &httptrace.ClientTrace{
		GotConn: func(info httptrace.GotConnInfo) {
			if host, _, err := net.SplitHostPort(info.Conn.RemoteAddr().String()); err == nil {
				e.remote = host
			}
		},
		TLSHandshakeDone: func(_ tls.ConnectionState, err error) {
			if err == nil && e.ConnectMS == nil {
				e.ConnectMS = ms(time.Since(start))
			}
		},
	}
	req, _ := http.NewRequestWithContext(httptrace.WithClientTrace(ctx, trace), http.MethodGet, base(t)+"/health", nil)
	req.Header.Set("User-Agent", userAgent)
	if resp, err := c.Do(req); err == nil {
		io.Copy(io.Discard, io.LimitReader(resp.Body, 1<<16))
		resp.Body.Close()
		e.HealthStatus = resp.StatusCode
	} else {
		e.Error = short(err)
	}

	// 2. Wallet gRPC. One more try removes single lost packets from the record.
	var info, tip map[uint64]pbField
	var err error
	for try := 0; try < 2; try++ {
		if info, err = p.unary(ctx, c, t, "GetLightdInfo"); err != nil {
			continue
		}
		t0 := time.Now()
		if tip, err = p.unary(ctx, c, t, "GetLatestBlock"); err == nil {
			e.LatencyMS = ms(time.Since(t0))
			break
		}
	}
	if err != nil {
		e.Error = short(err)
		return e
	}
	e.GRPCOK, e.Error = true, ""
	e.Version = string(info[1].bytes)
	e.Vendor = string(info[2].bytes)
	e.Node = string(info[14].bytes)
	e.chain = string(info[4].bytes)
	h := int64(tip[1].varint)
	e.Height = &h
	e.Hash = displayHash(tip[2].bytes)
	return e
}

// displayHash gives the block hash in the usual (reversed) hex form.
func displayHash(b []byte) string {
	r := make([]byte, len(b))
	for i := range b {
		r[len(b)-1-i] = b[i]
	}
	return hex.EncodeToString(r)
}

func (p *prober) reference(t Target) Reference {
	r := Reference{Name: t.ID}
	c := p.client()
	defer c.CloseIdleConnections()
	ctx, cancel := context.WithTimeout(context.Background(), 2*p.timeout)
	defer cancel()
	t0 := time.Now()
	tip, err := p.unary(ctx, c, t, "GetLatestBlock")
	if err != nil {
		r.Error = short(err)
		return r
	}
	r.LatencyMS = ms(time.Since(t0)) // includes the connect time
	h := int64(tip[1].varint)
	r.OK, r.Height = true, &h
	return r
}

// lookup reads a dotted path ("tip.height") from decoded JSON.
func lookup(v any, path string) (int64, bool) {
	for _, key := range strings.Split(path, ".") {
		m, ok := v.(map[string]any)
		if !ok {
			return 0, false
		}
		v = m[key]
	}
	f, ok := v.(float64)
	return int64(f), ok
}

func (p *prober) pir(cfg PIRConfig, c *http.Client, prod PIRProduct) PIRStatus {
	s := PIRStatus{ID: prod.ID, Label: prod.Label, Description: prod.Description, CheckedAt: stamp(nowUTC())}
	ctx, cancel := context.WithTimeout(context.Background(), p.timeout)
	defer cancel()
	url := base(Target{Host: cfg.Host, Port: cfg.Port}) + prod.Path
	req, _ := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	req.Header.Set("User-Agent", userAgent)
	t0 := time.Now()
	resp, err := c.Do(req)
	if err != nil {
		s.Status, s.Reason = "down", "No answer"
		return s
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	s.HTTPStatus = resp.StatusCode
	if err != nil || resp.StatusCode != http.StatusOK {
		s.Status, s.Reason = "down", fmt.Sprintf("HTTP %d", resp.StatusCode)
		if resp.StatusCode == http.StatusServiceUnavailable {
			s.Reason = "Not ready"
		}
		return s
	}
	s.LatencyMS = ms(time.Since(t0))
	s.Ready, s.Status, s.Reason = true, "operational", "Ready"
	var doc any
	if json.Unmarshal(body, &doc) == nil && prod.HeightField != "" {
		if h, ok := lookup(doc, prod.HeightField); ok {
			s.Height = &h
		}
	}
	return s
}

// ---- One run ----

func behind(top, h *int64) *int64 {
	if top == nil || h == nil {
		return nil
	}
	d := *top - *h
	if d < 0 {
		d = 0
	}
	return &d
}

func plural(n int64, word string) string {
	if n == 1 {
		return fmt.Sprintf("1 %s", word)
	}
	return fmt.Sprintf("%d %ss", n, word)
}

func collect(cfg Config, probe Probe) Status {
	p := &prober{service: cfg.GRPCService, timeout: time.Duration(cfg.Thresholds.TimeoutSeconds) * time.Second}
	st := Status{Schema: statusSchema, IntervalSeconds: cfg.IntervalSeconds, Probe: probe}
	st.Endpoints = make([]Endpoint, len(cfg.Endpoints))
	st.Network.References = make([]Reference, len(cfg.References))
	st.PIR = PIR{Host: cfg.PIR.Host, ServedFrom: cfg.PIR.ServedFrom, Products: make([]PIRStatus, len(cfg.PIR.Products))}

	var wg sync.WaitGroup
	for i, t := range cfg.Endpoints {
		wg.Add(1)
		go func() { defer wg.Done(); st.Endpoints[i] = p.endpoint(t) }()
	}
	for i, t := range cfg.References {
		wg.Add(1)
		go func() { defer wg.Done(); st.Network.References[i] = p.reference(t) }()
	}
	wg.Add(1)
	go func() { // PIR: one connection, one small GET for each product.
		defer wg.Done()
		c := p.client()
		defer c.CloseIdleConnections()
		for i, prod := range cfg.PIR.Products {
			st.PIR.Products[i] = p.pir(cfg.PIR, c, prod)
		}
	}()
	wg.Wait()
	st.GeneratedAt = stamp(nowUTC())

	// Heights: best of ours, best of the references.
	for i := range st.Endpoints {
		if h := st.Endpoints[i].Height; h != nil && (st.Network.BestHeight == nil || *h > *st.Network.BestHeight) {
			st.Network.BestHeight = h
		}
		if st.Network.Chain == "" {
			st.Network.Chain = st.Endpoints[i].chain
		}
	}
	for _, r := range st.Network.References {
		if r.Height != nil && (st.Network.ReferenceHeight == nil || *r.Height > *st.Network.ReferenceHeight) {
			st.Network.ReferenceHeight = r.Height
		}
	}

	// Tip hash that most of our endpoints give at each height.
	votes := map[int64]map[string]int{}
	for _, e := range st.Endpoints {
		if e.Height != nil && e.Hash != "" {
			if votes[*e.Height] == nil {
				votes[*e.Height] = map[string]int{}
			}
			votes[*e.Height][e.Hash]++
		}
	}
	regionOf := map[string]string{} // remote address -> region id
	for _, e := range st.Endpoints {
		if e.Kind == "region" && e.remote != "" {
			regionOf[e.remote] = e.ID
		}
	}

	th := cfg.Thresholds
	for i := range st.Endpoints {
		e := &st.Endpoints[i]
		e.BehindBest = behind(st.Network.BestHeight, e.Height)
		e.BehindNetwork = behind(st.Network.ReferenceHeight, e.Height)
		if e.Kind != "region" {
			e.RoutedTo = regionOf[e.remote]
		}
		lag := e.BehindNetwork
		if lag == nil {
			lag = e.BehindBest
		}
		switch {
		case !e.GRPCOK:
			e.Status, e.Reason = "down", "No answer to wallet requests"
		case minority(votes, e):
			e.Status, e.Reason = "degraded", "Chain tip is different from the other servers"
		case lag != nil && *lag > th.LagBlocks:
			e.Status, e.Reason = "degraded", plural(*lag, "block")+" behind"
		case e.HealthStatus != http.StatusOK && e.Kind == "region":
			e.Status, e.Reason = "failover", "Local server is not ready. A different region answers."
		case e.HealthStatus != http.StatusOK:
			e.Status, e.Reason = "failover", "Nearest server is not ready. A different region answers."
		case e.LatencyMS != nil && *e.LatencyMS > th.SlowMS:
			e.Status, e.Reason = "degraded", "Slow answers"
		default:
			e.Status, e.Reason = "operational", "Serving"
		}
		if e.Kind == "region" {
			st.Overall.RegionsTotal++
			if e.GRPCOK {
				st.Overall.RegionsServing++
			}
			if e.GRPCOK && e.HealthStatus == http.StatusOK {
				st.Overall.RegionsLocal++
			}
		}
	}

	st.PIR.Status = "operational"
	notReady := 0
	for i := range st.PIR.Products {
		s := &st.PIR.Products[i]
		s.BehindNetwork = behind(st.Network.ReferenceHeight, s.Height)
		if s.Ready && s.BehindNetwork != nil && *s.BehindNetwork > th.PIRLagBlocks {
			s.Status, s.Reason = "degraded", plural(*s.BehindNetwork, "block")+" behind"
		}
		if s.Status != "operational" {
			st.PIR.Status = "degraded"
		}
		if !s.Ready {
			notReady++
		}
	}
	if len(st.PIR.Products) > 0 && notReady == len(st.PIR.Products) {
		st.PIR.Status = "down"
	}

	st.Overall.Status = overall(st)
	return st
}

func minority(votes map[int64]map[string]int, e *Endpoint) bool {
	if e.Height == nil || e.Hash == "" {
		return false
	}
	mine := votes[*e.Height][e.Hash]
	for _, n := range votes[*e.Height] {
		if n > mine {
			return true
		}
	}
	return false
}

func overall(st Status) string {
	down, notOK, globalDown := 0, 0, false
	for _, e := range st.Endpoints {
		if e.Status == "down" {
			down++
			if e.Kind == "global" {
				globalDown = true
			}
		}
		if e.Status != "operational" {
			notOK++
		}
	}
	o := st.Overall
	switch {
	case globalDown || (o.RegionsTotal > 0 && o.RegionsServing*2 <= o.RegionsTotal):
		return "major_outage"
	case down > 0 || st.PIR.Status == "down":
		return "partial_outage"
	case notOK > 0 || st.PIR.Status != "operational":
		return "degraded"
	}
	return "operational"
}

// ---- Optional aggregate pushed from inside ----

type insideDoc struct {
	Schema      string            `json:"schema"`
	GeneratedAt string            `json:"generated_at"`
	Regions     map[string]Inside `json:"regions"`
}

func read(src string) ([]byte, error) {
	if strings.HasPrefix(src, "https://") || strings.HasPrefix(src, "http://") {
		c := &http.Client{Timeout: 10 * time.Second}
		resp, err := c.Get(src)
		if err != nil {
			return nil, err
		}
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			return nil, fmt.Errorf("HTTP %d", resp.StatusCode)
		}
		return io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	}
	return os.ReadFile(src)
}

// mergeInside copies the named fields only. Other fields never get to status.json.
func mergeInside(st *Status, src string, maxAge time.Duration) error {
	raw, err := read(src)
	if err != nil {
		return err
	}
	var doc insideDoc
	if err := json.Unmarshal(raw, &doc); err != nil {
		return err
	}
	if doc.Schema != insideSchema {
		return fmt.Errorf("schema %q, want %q", doc.Schema, insideSchema)
	}
	at, err := time.Parse(time.RFC3339, doc.GeneratedAt)
	if err != nil {
		return err
	}
	if age := time.Since(at); age > maxAge {
		return fmt.Errorf("too old (%s)", age.Round(time.Second))
	}
	for i := range st.Endpoints {
		e := &st.Endpoints[i]
		if in, ok := doc.Regions[e.ID]; ok && e.Kind == "region" {
			in.ObservedAt = doc.GeneratedAt
			e.Inside = &in
		}
	}
	return nil
}

// ---- History ----

func loadHistory(path string, days int) History {
	h := History{}
	if raw, err := os.ReadFile(path); err == nil {
		if err := json.Unmarshal(raw, &h); err != nil || h.Schema != historySchema {
			log.Printf("history: cannot use %s, starting a new one", path)
			h = History{}
		}
	}
	h.Schema, h.Days = historySchema, days
	if h.Uptime == nil {
		h.Uptime = map[string][]Day{}
	}
	if h.State == nil {
		h.State = map[string]*Run{}
	}
	if h.Incidents == nil {
		h.Incidents = []Incident{}
	}
	return h
}

type sample struct {
	key, name, status, reason string
	hide                      func() // show this component as operational
}

func samples(st *Status) []sample {
	var out []sample
	for i := range st.Endpoints {
		e := &st.Endpoints[i]
		out = append(out, sample{e.ID, e.Host, e.Status, e.Reason, func() {
			if e.Kind == "region" && !e.GRPCOK {
				st.Overall.RegionsServing++
			}
			if e.Kind == "region" && !(e.GRPCOK && e.HealthStatus == http.StatusOK) {
				st.Overall.RegionsLocal++
			}
			e.Pending, e.Status, e.Reason = e.Status, "operational", "Serving"
		}})
	}
	for i := range st.PIR.Products {
		p := &st.PIR.Products[i]
		out = append(out, sample{"pir." + p.ID, "PIR: " + p.Label, p.Status, p.Reason, func() {
			p.Pending, p.Status, p.Reason = p.Status, "operational", "Ready"
		}})
	}
	return out
}

// updateHistory adds one check to the history. A problem counts only when it lasts for
// `confirm` or longer: until then the component shows as operational in st, no incident
// opens and the checks count as good. When the problem is confirmed, the incident starts
// at the first bad check and those checks count as bad.
func updateHistory(h *History, st *Status, confirm time.Duration, manual []Incident) {
	now, _ := time.Parse(time.RFC3339, st.GeneratedAt)
	today := now.Format("2006-01-02")
	oldest := now.AddDate(0, 0, -(h.Days - 1)).Format("2006-01-02")
	h.GeneratedAt, h.Mock = st.GeneratedAt, st.Mock
	find := func(id string) *Incident { // valid until the next append
		for i := range h.Incidents {
			if id != "" && h.Incidents[i].ID == id {
				return &h.Incidents[i]
			}
		}
		return nil
	}
	seen := map[string]bool{}
	hidden := false

	for _, s := range samples(st) {
		seen[s.key] = true
		days := h.Uptime[s.key]
		if len(days) == 0 || days[len(days)-1].Date != today {
			days = append(days, Day{Date: today})
		}
		d := &days[len(days)-1]
		for len(days) > 1 && days[0].Date < oldest {
			days = days[1:]
		}
		h.Uptime[s.key] = days

		run := h.State[s.key]
		if run == nil {
			run = &Run{}
			h.State[s.key] = run
		}
		inc := find(run.Incident)
		d.Checks++
		if s.status == "operational" {
			d.Up++
			if inc != nil && inc.ResolvedAt == nil {
				at := st.GeneratedAt
				inc.ResolvedAt = &at
				inc.Updates = append(inc.Updates, Update{at, "Back to normal."})
			}
			*run = Run{}
			continue
		}
		if run.Bad == 0 {
			run.BadSince = st.GeneratedAt
		}
		run.Bad++
		since, _ := time.Parse(time.RFC3339, run.BadSince)
		if inc == nil && now.Sub(since) < confirm {
			d.Up++
			if s.status == "down" {
				run.PendingDown++
			} else {
				run.PendingDegraded++
			}
			s.hide()
			hidden = true
			continue
		}
		if s.status != "down" {
			d.Up++
		}
		if s.status == "degraded" || s.status == "failover" {
			d.Degraded++
		}
		// Confirmed: the earlier checks of this problem were bad too. They go to this day.
		d.Up -= min(run.PendingDown, d.Up)
		d.Degraded += min(run.PendingDegraded, d.Up-d.Degraded)
		run.PendingDown, run.PendingDegraded = 0, 0
		kind, severity := s.status, "minor"
		if s.status == "down" {
			kind, severity = "outage", "major"
		}
		if inc == nil {
			id := fmt.Sprintf("auto-%s-%s", s.key, strings.NewReplacer("-", "", ":", "").Replace(run.BadSince))
			h.Incidents = append(h.Incidents, Incident{
				ID: id, Auto: true, Kind: kind, Severity: severity, Title: title(s.name, kind),
				Affected: []string{s.key}, StartedAt: run.BadSince,
				Updates: []Update{{run.BadSince, s.reason + "."}},
			})
			run.Incident = id
		} else if inc != nil && inc.Kind != kind {
			inc.Kind, inc.Title = kind, title(s.name, kind)
			if severity == "major" {
				inc.Severity = severity
			}
			inc.Updates = append(inc.Updates, Update{st.GeneratedAt, s.reason + "."})
		}
	}
	if hidden {
		st.PIR.Status = pirStatus(st.PIR.Products)
		st.Overall.Status = overall(*st)
	}
	for key := range h.State { // components that left the config
		if !seen[key] {
			delete(h.State, key)
		}
	}

	// Incidents that an operator wrote replace the same id.
	for _, m := range manual {
		m.Auto = false
		if m.Updates == nil {
			m.Updates = []Update{}
		}
		if m.Affected == nil {
			m.Affected = []string{}
		}
		if cur := find(m.ID); cur != nil {
			*cur = m
		} else {
			h.Incidents = append(h.Incidents, m)
		}
	}
	cutoff := stamp(now.AddDate(0, 0, -h.Days))
	kept := h.Incidents[:0]
	for _, inc := range h.Incidents {
		if inc.Auto && inc.ResolvedAt != nil { // from before confirm_seconds: too short to show
			a, _ := time.Parse(time.RFC3339, inc.StartedAt)
			b, _ := time.Parse(time.RFC3339, *inc.ResolvedAt)
			if b.Sub(a) < confirm {
				continue
			}
		}
		if inc.ResolvedAt == nil || *inc.ResolvedAt >= cutoff {
			kept = append(kept, inc)
		}
	}
	h.Incidents = kept
	sort.SliceStable(h.Incidents, func(i, j int) bool { return h.Incidents[i].StartedAt > h.Incidents[j].StartedAt })
}

// pirStatus is the PIR status from the statuses that the page shows.
func pirStatus(products []PIRStatus) string {
	down, notOK := 0, 0
	for _, p := range products {
		if p.Status == "down" {
			down++
		}
		if p.Status != "operational" {
			notOK++
		}
	}
	switch {
	case len(products) > 0 && down == len(products):
		return "down"
	case notOK > 0:
		return "degraded"
	}
	return "operational"
}

func title(name, kind string) string {
	switch kind {
	case "outage":
		return name + " did not answer"
	case "failover":
		return name + " answered from a backup region"
	}
	return name + " was degraded"
}

// ---- Files ----

// writeJSON writes status.json with indents (people read it) and history.json compact.
func writeJSON(path string, v any, indent bool) error {
	raw, err := json.Marshal(v)
	if indent {
		raw, err = json.MarshalIndent(v, "", "  ")
	}
	if err != nil {
		return err
	}
	tmp, err := os.CreateTemp(filepath.Dir(path), ".tmp-*")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if _, err := tmp.Write(append(raw, '\n')); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	if err := os.Chmod(tmp.Name(), 0o644); err != nil {
		return err
	}
	return os.Rename(tmp.Name(), path) // readers never see a partial file
}

func loadConfig(path string) (Config, error) {
	var cfg Config
	raw, err := os.ReadFile(path)
	if err != nil {
		return cfg, err
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&cfg); err != nil {
		return cfg, fmt.Errorf("%s: %w", path, err)
	}
	def := func(v *int64, d int64) {
		if *v == 0 {
			*v = d
		}
	}
	def(&cfg.Thresholds.LagBlocks, 4)
	def(&cfg.Thresholds.PIRLagBlocks, 20)
	def(&cfg.Thresholds.SlowMS, 3000)
	if cfg.Thresholds.TimeoutSeconds == 0 {
		cfg.Thresholds.TimeoutSeconds = 8
	}
	if cfg.Thresholds.ConfirmSeconds == 0 {
		cfg.Thresholds.ConfirmSeconds = 300
	}
	if cfg.Thresholds.InsideMaxAgeS == 0 {
		cfg.Thresholds.InsideMaxAgeS = 300
	}
	if cfg.IntervalSeconds == 0 {
		cfg.IntervalSeconds = 60
	}
	if cfg.HistoryDays == 0 {
		cfg.HistoryDays = 90
	}
	if cfg.GRPCService == "" {
		cfg.GRPCService = "cash.z.wallet.sdk.rpc.CompactTxStreamer"
	}
	if len(cfg.Endpoints) == 0 {
		return cfg, errors.New("config has no endpoints")
	}
	return cfg, nil
}

func run(cfg Config, probe Probe, out, inside, incidents, pushURL string) error {
	st := collect(cfg, probe)
	if inside != "" {
		if err := mergeInside(&st, inside, time.Duration(cfg.Thresholds.InsideMaxAgeS)*time.Second); err != nil {
			log.Printf("inside aggregate ignored: %v", err)
		}
	}
	var manual []Incident
	if incidents != "" {
		raw, err := os.ReadFile(incidents)
		if err == nil {
			err = json.Unmarshal(raw, &manual)
		}
		if err != nil {
			log.Printf("incident file ignored: %v", err)
		}
	}
	if err := os.MkdirAll(out, 0o755); err != nil {
		return err
	}
	h := loadHistory(filepath.Join(out, "history.json"), cfg.HistoryDays)
	st.ConfirmSeconds = cfg.Thresholds.ConfirmSeconds
	updateHistory(&h, &st, time.Duration(cfg.Thresholds.ConfirmSeconds)*time.Second, manual)
	if err := writeJSON(filepath.Join(out, "history.json"), h, false); err != nil {
		return err
	}
	if err := writeJSON(filepath.Join(out, "status.json"), st, true); err != nil {
		return err
	}
	log.Printf("%s: %d/%d regions serving, %d local, PIR %s", st.Overall.Status,
		st.Overall.RegionsServing, st.Overall.RegionsTotal, st.Overall.RegionsLocal, st.PIR.Status)
	if pushURL != "" {
		for _, name := range []string{"status.json", "history.json"} {
			if err := push(pushURL, os.Getenv(pushTokenEnv), filepath.Join(out, name)); err != nil {
				return fmt.Errorf("push %s: %w", name, err)
			}
		}
	}
	return nil
}

const pushTokenEnv = "STATUS_PUSH_TOKEN"

// push sends one data file to the host of the page: PUT base/NAME with a bearer token.
func push(base, token, path string) error {
	raw, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	url := strings.TrimRight(base, "/") + "/" + filepath.Base(path)
	req, err := http.NewRequestWithContext(ctx, http.MethodPut, url, bytes.NewReader(raw))
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", userAgent)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	io.Copy(io.Discard, io.LimitReader(resp.Body, 1<<16))
	if resp.StatusCode/100 != 2 {
		return fmt.Errorf("HTTP %d", resp.StatusCode)
	}
	return nil
}

func main() {
	config := flag.String("config", "endpoints.json", "endpoint list")
	out := flag.String("out", ".", "directory for status.json and history.json")
	inside := flag.String("inside", "", "optional aggregate pushed from inside: file or URL")
	incidents := flag.String("incidents", "", "optional file with incidents that an operator wrote")
	name := flag.String("probe-name", "probe", "short name of this probe")
	location := flag.String("probe-location", "", "where this probe runs, for the page")
	loop := flag.Bool("loop", false, "run again after each interval")
	pushURL := flag.String("push", "", "optional URL of the data directory on the host of the page; each file goes there with PUT and the token in "+pushTokenEnv)
	flag.Parse()
	log.SetFlags(log.LUTC | log.Ldate | log.Ltime)

	cfg, err := loadConfig(*config)
	if err != nil {
		log.Fatal(err)
	}
	probe := Probe{Name: *name, Location: *location}
	for {
		if err := run(cfg, probe, *out, *inside, *incidents, *pushURL); err != nil {
			if !*loop {
				log.Fatal(err)
			}
			log.Print(err)
		}
		if !*loop {
			return
		}
		time.Sleep(time.Duration(cfg.IntervalSeconds) * time.Second)
	}
}
