package core

import (
	"fmt"
	"sync"
	"time"
)

// Step states.
const (
	Pending = "pending"
	Running = "running"
	Done    = "done"
	Skipped = "skipped"
	Failed  = "error"
)

// StepInfo is one line of the progress list shown to the user.
type StepInfo struct {
	ID     string  `json:"id"`
	Title  string  `json:"title"`
	State  string  `json:"state"`
	Detail string  `json:"detail"`
	Frac   float64 `json:"frac"`
	Weight float64 `json:"-"`
}

// Progress is the thread-safe model behind the progress window: weighted steps, a log, an overall percentage.
type Progress struct {
	mu       sync.Mutex
	steps    []*StepInfo
	logs     []string
	state    string // idle | running | done | failed
	err      string
	cur      *StepInfo
	started  time.Time
	finished time.Time
	sink     func(string)
}

func NewProgress(steps []StepInfo, sink func(string)) *Progress {
	p := &Progress{state: "idle", sink: sink}
	for i := range steps {
		s := steps[i]
		s.State = Pending
		p.steps = append(p.steps, &s)
	}
	return p
}

func (p *Progress) find(id string) *StepInfo {
	for _, s := range p.steps {
		if s.ID == id {
			return s
		}
	}
	return nil
}

func (p *Progress) Start() {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.state, p.err, p.started, p.finished = "running", "", time.Now(), time.Time{}
	for _, s := range p.steps {
		s.State, s.Detail, s.Frac = Pending, "", 0
	}
}

// Resume puts a run that was marked failed back to running (used when a non-critical step fails).
func (p *Progress) Resume() {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.state, p.err = "running", ""
}

func (p *Progress) Begin(id string) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if s := p.find(id); s != nil {
		s.State, s.Frac = Running, 0
		p.cur = s
		p.logLocked("== " + s.Title)
	}
}

// Frac sets how far through the current step we are (0..1).
func (p *Progress) Frac(f float64) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.cur != nil {
		if f < 0 {
			f = 0
		}
		if f > 1 {
			f = 1
		}
		if f > p.cur.Frac {
			p.cur.Frac = f
		}
	}
}

func (p *Progress) Detail(s string) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.cur != nil {
		p.cur.Detail = s
	}
}

func (p *Progress) Logf(format string, a ...any) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.logLocked(fmt.Sprintf(format, a...))
}

func (p *Progress) logLocked(line string) {
	stamp := time.Now().Format("15:04:05 ") + line
	p.logs = append(p.logs, stamp)
	if len(p.logs) > 5000 {
		p.logs = p.logs[len(p.logs)-4000:]
	}
	if p.sink != nil {
		p.sink(stamp)
	}
}

func (p *Progress) Complete(detail string) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.cur != nil {
		p.cur.State, p.cur.Frac = Done, 1
		if detail != "" {
			p.cur.Detail = detail
		}
		p.cur = nil
	}
}

func (p *Progress) Skip(reason string) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.cur != nil {
		p.cur.State, p.cur.Frac, p.cur.Detail = Skipped, 1, reason
		p.logLocked("   skipped: " + reason)
		p.cur = nil
	}
}

func (p *Progress) Fail(err error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.cur != nil {
		p.cur.State = Failed
		p.cur.Detail = err.Error()
		p.cur = nil
	}
	p.state, p.err, p.finished = "failed", err.Error(), time.Now()
	p.logLocked("ERROR: " + err.Error())
}

func (p *Progress) Finish() {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.state, p.finished = "done", time.Now()
	p.logLocked("Finished.")
}

func (p *Progress) State() string {
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.state
}

// Snapshot is the JSON the UI polls. `since` is the log index the client already has.
type Snapshot struct {
	State   string     `json:"state"`
	Error   string     `json:"error"`
	Percent float64    `json:"percent"`
	Steps   []StepInfo `json:"steps"`
	Log     []string   `json:"log"`
	LogNext int        `json:"logNext"`
	Elapsed float64    `json:"elapsed"`
	Current string     `json:"current"`
}

func (p *Progress) Snapshot(since int) Snapshot {
	p.mu.Lock()
	defer p.mu.Unlock()
	var total, done float64
	snap := Snapshot{State: p.state, Error: p.err}
	for _, s := range p.steps {
		total += s.Weight
		switch s.State {
		case Done, Skipped:
			done += s.Weight
		case Running:
			done += s.Weight * s.Frac
			snap.Current = s.Title
		}
		snap.Steps = append(snap.Steps, *s)
	}
	if total > 0 {
		snap.Percent = done / total * 100
	}
	if p.state == "done" {
		snap.Percent = 100
	}
	if since < 0 || since > len(p.logs) {
		since = 0
	}
	snap.Log = append([]string(nil), p.logs[since:]...)
	snap.LogNext = len(p.logs)
	if !p.started.IsZero() {
		end := p.finished
		if end.IsZero() {
			end = time.Now()
		}
		snap.Elapsed = end.Sub(p.started).Seconds()
	}
	return snap
}
