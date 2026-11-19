package main

import (
	"testing"
	"time"
)

func TestPBDecode(t *testing.T) {
	// BlockID{height: 300, hash: 0x0102}
	got, err := pbDecode([]byte{0x08, 0xac, 0x02, 0x12, 0x02, 0x01, 0x02})
	if err != nil || got[1].varint != 300 || displayHash(got[2].bytes) != "0201" {
		t.Fatalf("got %+v, %v", got, err)
	}
	if _, err := pbDecode([]byte{0x12, 0x09, 0x01}); err == nil {
		t.Fatal("short field: want an error")
	}
}

func snapshot(at time.Time, status string) Status {
	h := int64(100)
	return Status{
		GeneratedAt: stamp(at),
		Endpoints:   []Endpoint{{Target: Target{ID: "de", Kind: "region", Host: "de.example"}, Status: status, Reason: "Reason", Height: &h}},
	}
}

func TestIncidentLifecycle(t *testing.T) {
	h := History{Schema: historySchema, Days: 90, Uptime: map[string][]Day{}, State: map[string]*Run{}}
	at := time.Date(2026, 1, 1, 23, 58, 0, 0, time.UTC)
	step := func(status string) {
		updateHistory(&h, snapshot(at, status), 2, nil)
		at = at.Add(time.Minute)
	}

	step("operational")
	step("failover") // one bad check: no incident yet
	if len(h.Incidents) != 0 {
		t.Fatalf("incident after one bad check: %+v", h.Incidents)
	}
	step("failover") // second bad check, on the next UTC day
	if len(h.Incidents) != 1 || h.Incidents[0].Kind != "failover" || h.Incidents[0].StartedAt != "2026-01-01T23:59:00Z" {
		t.Fatalf("want one failover incident from the first bad check, got %+v", h.Incidents)
	}
	step("down") // gets worse: same incident
	if len(h.Incidents) != 1 || h.Incidents[0].Kind != "outage" || h.Incidents[0].Severity != "major" {
		t.Fatalf("want the incident to become an outage, got %+v", h.Incidents)
	}
	step("operational")
	if h.Incidents[0].ResolvedAt == nil || h.State["de"].Incident != "" {
		t.Fatalf("want the incident resolved, got %+v", h.Incidents[0])
	}

	days := h.Uptime["de"]
	if len(days) != 2 || days[0] != (Day{"2026-01-01", 2, 2, 1}) || days[1] != (Day{"2026-01-02", 3, 2, 1}) {
		t.Fatalf("day buckets: %+v", days)
	}

	// Old days and old resolved incidents leave the file.
	at = at.AddDate(0, 0, 200)
	step("operational")
	if len(h.Uptime["de"]) != 1 || len(h.Incidents) != 0 {
		t.Fatalf("want old data removed, got %+v %+v", h.Uptime["de"], h.Incidents)
	}
}

func TestManualIncidentReplacesSameID(t *testing.T) {
	h := History{Schema: historySchema, Days: 90, Uptime: map[string][]Day{}, State: map[string]*Run{}}
	at := time.Date(2026, 1, 1, 12, 0, 0, 0, time.UTC)
	m := Incident{ID: "m1", Kind: "maintenance", Severity: "maintenance", Title: "First", StartedAt: stamp(at)}
	updateHistory(&h, snapshot(at, "operational"), 2, []Incident{m})
	m.Title = "Second"
	updateHistory(&h, snapshot(at.Add(time.Minute), "operational"), 2, []Incident{m})
	if len(h.Incidents) != 1 || h.Incidents[0].Title != "Second" || h.Incidents[0].Auto {
		t.Fatalf("got %+v", h.Incidents)
	}
}
