# Dynamis web app

React + TypeScript + Vite frontend for the Dynamis API. See the [Web demo](../README.md#web-demo)
for the application features and [deployment guide](../deploy/DEPLOY.md) for self-hosting the
prebuilt API and Web images.

## Local development

Use Node.js 22.24.0 as in CI. For real-model API development, start the backend on port 8000
with the approved private inference wheel and matching checkpoint, as described in the root
[development instructions](../README.md#development).

```bash
npm ci
npm run dev     # http://localhost:5173, proxies /api (incl. the WebSocket) to uvicorn on :8000
npm run build   # type-check + production build into dist/ (served by Caddy in Docker)
npm run lint
npm test        # run the frontend unit and component tests
```

The Playwright integration suite exercises an isolated full stack. After starting a disposable
test stack, install Chromium and provide its exact URL (use the published port of that stack):

```bash
npx playwright install --with-deps chromium --only-shell
DYNAMIS_E2E_URL=http://127.0.0.1:18080 npm run test:e2e
```

The clean Ubuntu staging verification in the [root README](../README.md#clean-ubuntu-self-host-verification)
used command-line HTTP and WebSocket tests. Browser integration is verified separately in CI.

## Source layout

- `src/api.ts` is the typed API client, plus SSE job following and the WebSocket URL.
- `src/can.ts` is the browser-side CAN decoder. It mirrors `dynamis.telemetry.can`.
- `src/pages/` has one component per tab. `src/components/` has the shared UI and chart chrome.
