package main

import (
	"bytes"
	"encoding/csv"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
)

type wireEntry struct {
	Source    string `json:"source"`
	SourcePin string `json:"source_pin"`
	Target    string `json:"target"`
	TargetPin string `json:"target_pin"`
	Signal    string `json:"signal"`
}

var wiringFields = []string{"source", "source_pin", "target", "target_pin", "signal"}

func wirePairKey(a, aPin, b, bPin string) string {
	ep1 := a + ":" + aPin
	ep2 := b + ":" + bPin
	if ep1 > ep2 {
		ep1, ep2 = ep2, ep1
	}
	return ep1 + "\x00" + ep2
}

func parseEndpoint(raw string) (string, string, error) {
	part, pin, ok := strings.Cut(raw, ":")
	part = strings.TrimSpace(part)
	pin = strings.TrimSpace(pin)
	if !ok || part == "" || pin == "" {
		return "", "", fmt.Errorf("invalid endpoint %q (expected part:pin)", raw)
	}
	return part, pin, nil
}

func resolveWiringFile(root string) (string, string, error) {
	if root == "" {
		root = "."
	}
	absRoot, err := filepath.Abs(root)
	if err != nil {
		return "", "", err
	}
	_, obj, err := loadRawProductMap(absRoot)
	if err != nil {
		return "", "", err
	}
	hw, ok := obj["hardware"].(map[string]any)
	if !ok {
		return "", "", fmt.Errorf("product.json has no hardware.connections definition")
	}
	if onboard, ok := hw["onboard"].(bool); ok && onboard {
		return "", "", fmt.Errorf("this Product uses onboard wiring (no hardware.connections CSV)")
	}
	rel, ok := hw["connections"].(string)
	if !ok || strings.TrimSpace(rel) == "" {
		return "", "", fmt.Errorf("product.json has no hardware.connections definition")
	}
	full, err := productPath(absRoot, rel)
	if err != nil {
		return "", "", err
	}
	return full, rel, nil
}

func readWiringCSV(path string) ([]wireEntry, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	data = bytes.TrimPrefix(data, []byte{0xef, 0xbb, 0xbf})
	r := csv.NewReader(bytes.NewReader(data))
	r.FieldsPerRecord = -1
	rows, err := r.ReadAll()
	if err != nil {
		return nil, fmt.Errorf("%s: %w", filepath.Base(path), err)
	}
	if len(rows) == 0 {
		return nil, fmt.Errorf("%s must contain %s", filepath.Base(path), strings.Join(wiringFields, ", "))
	}
	headerIdx := make(map[string]int, len(rows[0]))
	for i, name := range rows[0] {
		headerIdx[strings.TrimSpace(name)] = i
	}
	for _, req := range wiringFields {
		if _, ok := headerIdx[req]; !ok {
			return nil, fmt.Errorf("%s must contain %s", filepath.Base(path), strings.Join(wiringFields, ", "))
		}
	}

	wires := make([]wireEntry, 0, len(rows)-1)
	seen := make(map[string]bool, len(rows)-1)
	for i, row := range rows[1:] {
		lineNum := i + 2
		get := func(col string) string {
			idx := headerIdx[col]
			if idx >= len(row) {
				return ""
			}
			return strings.TrimSpace(row[idx])
		}
		w := wireEntry{
			Source:    get("source"),
			SourcePin: get("source_pin"),
			Target:    get("target"),
			TargetPin: get("target_pin"),
			Signal:    get("signal"),
		}
		if w.Source == "" || w.SourcePin == "" || w.Target == "" || w.TargetPin == "" || w.Signal == "" {
			return nil, fmt.Errorf("%s:%d: missing endpoint or signal", filepath.Base(path), lineNum)
		}
		if w.Source == w.Target && w.SourcePin == w.TargetPin {
			return nil, fmt.Errorf("%s:%d: self-connection or duplicate wire", filepath.Base(path), lineNum)
		}
		key := wirePairKey(w.Source, w.SourcePin, w.Target, w.TargetPin)
		if seen[key] {
			return nil, fmt.Errorf("%s:%d: self-connection or duplicate wire", filepath.Base(path), lineNum)
		}
		seen[key] = true
		wires = append(wires, w)
	}
	return wires, nil
}

func formatWiringCSV(wires []wireEntry) (string, error) {
	var buf bytes.Buffer
	w := csv.NewWriter(&buf)
	if err := w.Write(wiringFields); err != nil {
		return "", err
	}
	for _, e := range wires {
		if err := w.Write([]string{e.Source, e.SourcePin, e.Target, e.TargetPin, e.Signal}); err != nil {
			return "", err
		}
	}
	w.Flush()
	if err := w.Error(); err != nil {
		return "", err
	}
	return buf.String(), nil
}

func runProductWiring(root string, args []string, out io.Writer) error {
	if len(args) == 0 || args[0] == "--help" || args[0] == "-h" {
		fmt.Fprintln(out, "Usage: evv product [--root DIR] wiring <list [--json] | validate | add SRC:PIN DST:PIN SIGNAL | remove SRC:PIN DST:PIN>")
		return nil
	}
	op := args[0]
	args = args[1:]

	csvPath, relPath, err := resolveWiringFile(root)
	if err != nil {
		return err
	}
	wires, err := readWiringCSV(csvPath)
	if err != nil {
		return err
	}

	switch op {
	case "validate":
		if len(args) != 0 {
			return fmt.Errorf("usage: evv product [--root DIR] wiring validate")
		}
		fmt.Fprintf(out, "OK: %d wires (%s)\n", len(wires), relPath)
		return nil

	case "list":
		asJSON := false
		for _, a := range args {
			if a == "--json" {
				asJSON = true
				continue
			}
			return fmt.Errorf("unknown option %q for wiring list", a)
		}
		if asJSON {
			encoded, err := json.MarshalIndent(wires, "", "  ")
			if err != nil {
				return err
			}
			fmt.Fprintln(out, string(encoded))
			return nil
		}
		fmt.Fprintf(out, "%-3s %-18s %-18s %s\n", "#", "SOURCE", "TARGET", "SIGNAL")
		for i, w := range wires {
			fmt.Fprintf(out, "%-3d %-18s %-18s %s\n", i+1, w.Source+":"+w.SourcePin, w.Target+":"+w.TargetPin, w.Signal)
		}
		return nil

	case "add":
		if len(args) != 3 {
			return fmt.Errorf("usage: evv product [--root DIR] wiring add SRC:PIN DST:PIN SIGNAL")
		}
		src, srcPin, err := parseEndpoint(args[0])
		if err != nil {
			return err
		}
		dst, dstPin, err := parseEndpoint(args[1])
		if err != nil {
			return err
		}
		sig := strings.TrimSpace(args[2])
		if sig == "" {
			return fmt.Errorf("signal cannot be empty")
		}
		if src == dst && srcPin == dstPin {
			return fmt.Errorf("cannot add self-connection %s:%s", src, srcPin)
		}
		key := wirePairKey(src, srcPin, dst, dstPin)
		for _, existing := range wires {
			if wirePairKey(existing.Source, existing.SourcePin, existing.Target, existing.TargetPin) == key {
				return fmt.Errorf("duplicate wire between %s:%s and %s:%s", src, srcPin, dst, dstPin)
			}
		}
		wires = append(wires, wireEntry{
			Source: src, SourcePin: srcPin, Target: dst, TargetPin: dstPin, Signal: sig,
		})
		content, err := formatWiringCSV(wires)
		if err != nil {
			return err
		}
		if err := writeSnapshot(csvPath, content); err != nil {
			return err
		}
		fmt.Fprintf(out, "Added %s:%s <-> %s:%s (%s)\n", src, srcPin, dst, dstPin, sig)
		return nil

	case "remove":
		if len(args) != 2 {
			return fmt.Errorf("usage: evv product [--root DIR] wiring remove SRC:PIN DST:PIN")
		}
		src, srcPin, err := parseEndpoint(args[0])
		if err != nil {
			return err
		}
		dst, dstPin, err := parseEndpoint(args[1])
		if err != nil {
			return err
		}
		key := wirePairKey(src, srcPin, dst, dstPin)
		kept := make([]wireEntry, 0, len(wires))
		removed := false
		for _, existing := range wires {
			if wirePairKey(existing.Source, existing.SourcePin, existing.Target, existing.TargetPin) == key {
				removed = true
				continue
			}
			kept = append(kept, existing)
		}
		if !removed {
			return fmt.Errorf("wire not found between %s:%s and %s:%s", src, srcPin, dst, dstPin)
		}
		content, err := formatWiringCSV(kept)
		if err != nil {
			return err
		}
		if err := writeSnapshot(csvPath, content); err != nil {
			return err
		}
		fmt.Fprintf(out, "Removed %s:%s <-> %s:%s\n", src, srcPin, dst, dstPin)
		return nil

	default:
		return fmt.Errorf("unknown wiring action %q (expected list, validate, add, or remove)", op)
	}
}
