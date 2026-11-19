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
	at := time.Date(2026, 1, 1, 23, 54, 0, 0, time.UTC)
	step := func(status string) Status {
		st := snapshot(at, status)
		updateHistory(&h, &st, 5*time.Minute, nil)
		at = at.Add(time.Minute)
		return st
	}

	step("operational")
	// A problem of 4 minutes: no incident, the page shows operational, the checks count as good.
	for i := 0; i < 4; i++ {
		st := step("down")
		if e := st.Endpoints[0]; e.Status != "operational" || e.Pending != "down" || st.Overall.Status != "operational" {
			t.Fatalf("short problem shows: %+v, overall %s", e, st.Overall.Status)
		}
	}
	step("operational") // 23:59
	if len(h.Incidents) != 0 || h.Uptime["de"][0] != (Day{"2026-01-01", 6, 6, 0}) {
		t.Fatalf("short problem left a trace: %+v %+v", h.Incidents, h.Uptime["de"])
	}

	// A problem that lasts: 5 checks are pending, the 6th is 5 minutes after the first.
	for i := 0; i < 5; i++ { // 00:00 to 00:04
		step("failover")
	}
	if len(h.Incidents) != 0 {
		t.Fatalf("incident before 5 minutes: %+v", h.Incidents)
	}
	st := step("failover") // 00:05
	if len(h.Incidents) != 1 || h.Incidents[0].Kind != "failover" || h.Incidents[0].StartedAt != "2026-01-02T00:00:00Z" {
		t.Fatalf("want one failover incident from the first bad check, got %+v", h.Incidents)
	}
	if e := st.Endpoints[0]; e.Status != "failover" || e.Pending != "" {
		t.Fatalf("confirmed problem does not show: %+v", e)
	}
	step("down") // gets worse: same incident, shows at once
	if len(h.Incidents) != 1 || h.Incidents[0].Kind != "outage" || h.Incidents[0].Severity != "major" {
		t.Fatalf("want the incident to become an outage, got %+v", h.Incidents)
	}
	step("operational")
	if h.Incidents[0].ResolvedAt == nil || h.State["de"].Incident != "" {
		t.Fatalf("want the incident resolved, got %+v", h.Incidents[0])
	}

	// The pending checks count as bad from the moment of confirmation: 6 failover, 1 down, 1 good.
	days := h.Uptime["de"]
	if len(days) != 2 || days[1] != (Day{"2026-01-02", 8, 7, 6}) {
		t.Fatalf("day buckets: %+v", days)
	}

	// Old days and old resolved incidents leave the file.
	at = at.AddDate(0, 0, 200)
	step("operational")
	if len(h.Uptime["de"]) != 1 || len(h.Incidents) != 0 {
		t.Fatalf("want old data removed, got %+v %+v", h.Uptime["de"], h.Incidents)
	}
}

func TestShortAutoIncidentIsRemoved(t *testing.T) {
	h := History{Schema: historySchema, Days: 90, Uptime: map[string][]Day{}, State: map[string]*Run{}}
	at := time.Date(2026, 1, 1, 12, 0, 0, 0, time.UTC)
	end := stamp(at.Add(3 * time.Minute))
	h.Incidents = []Incident{{ID: "auto-de-old", Auto: true, Kind: "failover", StartedAt: stamp(at), ResolvedAt: &end}}
	st := snapshot(at.Add(time.Hour), "operational")
	updateHistory(&h, &st, 5*time.Minute, nil)
	if len(h.Incidents) != 0 {
		t.Fatalf("got %+v", h.Incidents)
	}
}

func TestManualIncidentReplacesSameID(t *testing.T) {
	h := History{Schema: historySchema, Days: 90, Uptime: map[string][]Day{}, State: map[string]*Run{}}
	at := time.Date(2026, 1, 1, 12, 0, 0, 0, time.UTC)
	m := Incident{ID: "m1", Kind: "maintenance", Severity: "maintenance", Title: "First", StartedAt: stamp(at)}
	st := snapshot(at, "operational")
	updateHistory(&h, &st, 5*time.Minute, []Incident{m})
	m.Title = "Second"
	st = snapshot(at.Add(time.Minute), "operational")
	updateHistory(&h, &st, 5*time.Minute, []Incident{m})
	if len(h.Incidents) != 1 || h.Incidents[0].Title != "Second" || h.Incidents[0].Auto {
		t.Fatalf("got %+v", h.Incidents)
	}
}
