# Load testing with the echoclient Go SDK

Example: write KV v2 secrets at 200 rps with 10 workers (`token`: root token, e.g. from `init.json`):

```go
import (
    "github.com/tsaarni/echoclient/client"
    "github.com/tsaarni/echoclient/metrics"
    "github.com/tsaarni/echoclient/worker"
)

httpClient := client.NewMeasuringHTTPClient()

var counter atomic.Int64
pool := worker.NewWorkerPool(
    func(ctx context.Context, _ *worker.WorkerPool) error {
        i := counter.Add(1)
        body := bytes.NewReader([]byte(`{"data":{"value":"test"}}`))
        req, _ := http.NewRequestWithContext(ctx, "POST", fmt.Sprintf("http://127.0.0.1:8200/v1/secret/data/key-%d", i), body)
        req.Header.Set("X-Vault-Token", token)
        resp, err := httpClient.Do(req)
        if err == nil { io.Copy(io.Discard, resp.Body); resp.Body.Close() }
        return err
    },
    worker.WithConcurrency(10),
    worker.WithRateLimit(200, 200),
    worker.WithRepetitions(1000),
)
pool.Launch()
pool.Wait()
metrics.DumpMetricsJSON(os.Stdout)
```

For the echoclient CLI and other options, see the `echoclient` skill. Details in the source code: local copy `~/work/echoclient/`, GitHub https://github.com/tsaarni/echoclient
