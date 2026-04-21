# SlicerServer

Exposes the logic and widget APIs of every installed Slicer module as schema-described
HTTP endpoints, plus live MRML scene events over Server-Sent Events. A minimal web
client (bundled) generates a form per method from the JSON schema and populates MRML
node pickers live.

> **Trusted client only.** No authentication, no sandbox, no origin policy.
> Intended for developer tooling, test harnesses, and demo workflows on localhost.
> See [`docs/vision.md`](docs/vision.md) for the longer-term sandboxed story.

## Status

Early prototype. Planned milestones in [`docs/mvp-plan.md`](docs/mvp-plan.md).

## Layout

```
SlicerServer/                    extension top level
├── CMakeLists.txt
├── docs/
│   ├── vision.md                sandboxed-modules long-term vision
│   └── mvp-plan.md              what this extension actually builds first
└── SlicerServer/                the scripted loadable module
    ├── CMakeLists.txt
    ├── SlicerServer.py
    ├── SlicerServerLib/
    └── Resources/
```

## Requires

A Slicer build that includes the `KEEP_OPEN` socket-takeover hook in the built-in
`WebServer` module (added in
`Modules/Scripted/WebServer/WebServerLib/BaseRequestHandler.py` and
`Modules/Scripted/WebServer/WebServer.py`). SSE streaming of scene events depends on
that hook. Request/response endpoints work without it.
