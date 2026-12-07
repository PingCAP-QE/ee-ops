// Test-only renderer for the small ESO v2 function subset used by zot.
// Semantics follow external-secrets v2.8.0 runtime/template/v2:
// missingkey=error, encoding/json helpers, reflect kindIs and fail.
// This is not a substitute for validating the deployed ESO reconciliation.
package main

import (
	"encoding/json"
	"errors"
	"os"
	"reflect"
	"strings"
	"text/template"
)

func main() {
	if err := run(); err != nil {
		// Do not print template data or rendered credentials on rejection.
		_, _ = os.Stderr.WriteString("template rejected\n")
		os.Exit(1)
	}
}

func run() error {
	if len(os.Args) != 2 {
		return errors.New("expected template path")
	}
	source, err := os.ReadFile(os.Args[1])
	if err != nil {
		return err
	}
	data := map[string]string{}
	if err := json.NewDecoder(os.Stdin).Decode(&data); err != nil {
		return err
	}
	funcs := template.FuncMap{
		"mustFromJson": func(value string) (any, error) {
			var decoded any
			err := json.Unmarshal([]byte(value), &decoded)
			return decoded, err
		},
		"mustToJson": func(value any) (string, error) {
			encoded, err := json.Marshal(value)
			return string(encoded), err
		},
		"kindIs": func(kind string, value any) bool {
			return reflect.ValueOf(value).Kind().String() == kind
		},
		"fail": func(message string) (string, error) {
			return "", errors.New(message)
		},
		"replace": func(old, replacement, value string) string {
			return strings.ReplaceAll(value, old, replacement)
		},
	}
	tmpl, err := template.New("config.json").Option("missingkey=error").Funcs(funcs).Parse(string(source))
	if err != nil {
		return err
	}
	return tmpl.Execute(os.Stdout, data)
}
