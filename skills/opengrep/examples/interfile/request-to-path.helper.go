package p

import "net/http"

func h(w http.ResponseWriter, r *http.Request) {
	n := r.FormValue("name")
	load(n)
	loadSafe(safeName(n))
}
