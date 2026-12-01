# Development Guide

## Prerequisites

- **Go 1.26.10+** (`go.mod` — `go 1.26.10`)
- **gpgme-devel** (RHEL/Fedora) or **libgpgme-dev** (Debian) — CGO dependency for image inspection
- **Podman** or **Docker** — containerized builds run by default
- **qemu-user-static** — required only for multi-arch builds via `docker buildx`

## Build Commands

```bash
make build                  # Local build (requires gpgme-devel, CGO_ENABLED=1)
make docker-build IMG=<img> # Single-arch container image
make docker-buildx IMG=<img> # Multi-arch image (linux/arm64,linux/amd64)
make rpm-lockfile           # Regenerate rpms.lock.yaml for Konflux hermetic builds
```

**Containerized vs local execution:** `make build` compiles the binary on the host. Targets that use `DOCKER_CMD` run inside a container (`BUILD_IMAGE`) by default; set `NO_DOCKER=1` in the environment or `.env` file to run those targets locally. See `dotenv.example` for all options.

## Operator Image Build (Dockerfile)

The standard `Dockerfile` is the single build definition for local, CI and
Konflux builds (consolidated in MULTIARCH-6532). It builds `manager` and
`enoexec-daemon` with `CGO_ENABLED=1` and `GOEXPERIMENT=strictfipsruntime` on
the `ubi9/go-toolset` builder (a Red Hat toolchain — upstream `golang` images
do **not** support the `strictfipsruntime` experiment). A tools stage installs
runtime packages into `ubi9/ubi-micro` using `dnf --installroot`, then
`hack/trim-runtime.py` assembles a shell-free `scratch` filesystem running as
non-root user `65532:65532`. Binaries retain `/manager` and `/enoexec-daemon` paths.

The trimmer keeps GPG helpers, their shared libraries and architecture-specific
loaders, CA certificates, crypto configuration/providers, NSS modules and package
licenses. Required file copies and dependency discovery fail the build on error.
No shell, package manager, Python or source RPM database is shipped.

`/usr/share/mto/runtime.spdx.json` records retained files, SHA-256 checksums and
originating RPM versions/purls. It describes retained file subsets, not complete
installed RPMs, and complements rather than replaces Konflux's Go module SBOM.
RPM-database scanners cannot inventory this image: extract this SPDX document
and supply it explicitly to an SPDX-capable scanner. Konflux's generated/attached
SBOM must be checked for retained RPM coverage before release; automatic merging
of this embedded inventory is not assumed.

Run `make verify-runtime-image IMG=<image>` to inspect the image externally and
check file inventory, absent shells/package managers, binary startup and real
GPG signature verification (including a tampered-message negative control).
Requires host Python 3.9+, tar and the configured container engine.
Run `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s hack -p test_trim_runtime.py`
for dependency parser, copy and inventory regression tests.

**gpgme-devel dependency:** the builder stage installs `gpgme-devel` from the
public UBI 9 CodeReady Builder repository. Locally this resolves online from
the public UBI CDN; no Red Hat entitlement is needed. In Konflux hermetic
builds the RPMs come from the prefetched local repository instead (below).

### Konflux Hermetic RPM Prefetching

The Konflux operator PipelineRuns (`.tekton/multiarch-tuning-operator-{pull-request,push}.yaml`)
prefetch both Go modules and RPMs (`prefetch-input` contains a `gomod` entry and
two `rpm` entries). The RPM inputs are:

- `rpms.in.yaml` (repository root) — packages to resolve (`gpgme-devel`), target
  arches (x86_64, aarch64, ppc64le, s390x) and the builder image used as
  resolution context (`ubi9/go-toolset`)
- `rpms.lock.yaml` (repository root) — generated lockfile with the pinned RPMs
  and SRPMs (everything not already installed in the builder image)
- `runtime/rpms.in.yaml` and `runtime/rpms.lock.yaml` — the runtime package
  closure for the UBI 9 micro based runtime image (`gpgme`, `gnupg2`,
  `ca-certificates`, `openssl-libs`), resolved against `ubi9/ubi-micro`, which
  the Dockerfile's tools stage installs with `dnf --installroot`
- `ubi9.repo` — public UBI 9 repository definitions used for resolution (the
  runtime input references it as `../ubi9.repo`)

During the hermetic build the pipeline mounts the prefetched RPMs as a local
repository over `/etc/yum.repos.d`, so the `dnf install -y gpgme-devel` in the
builder stage and the `dnf --installroot` in the runtime tools stage both work
without network access. The latter explicitly sets
`--setopt=reposdir=/etc/yum.repos.d` to avoid the public repositories inside the installroot.

**Regenerating the lockfile** (required whenever the builder image version
changes, packages are added/removed, or dependencies drift):

```bash
make rpm-lockfile
```

This requires the [rpm-lockfile-prototype](https://github.com/konflux-ci/rpm-lockfile-prototype)
tool with system dnf bindings and network access to the public UBI CDN. The
lockfile is always regenerated with the tool — never hand-edited.

## Code Quality Pipeline

`make test` runs the full pipeline in order:

```bash
make manifests    # Regenerate CRDs, RBAC, webhook config (controller-gen)
make generate     # Regenerate DeepCopy implementations (controller-gen)
make envtest      # Install setup-envtest tooling if needed
make fmt          # gofmt -s (hack/go-fmt.sh)
make vet          # go vet ./...
make goimports    # Import grouping check (hack/goimports.sh)
make gosec        # SAST security scan (hack/gosec.sh)
make lint         # golangci-lint v2.15.0 (hack/golangci-lint.sh)
make unit         # Ginkgo unit/integration tests with coverage
```

**CI enforcement:** `make verify-diff` (`hack/verify-diff.sh`) checks for untracked files and uncommitted changes — run after any generation target.

## Common Tasks

### Add or modify API fields

1. Edit types in `api/v1beta1/` (e.g., `clusterpodplacementconfig_types.go`)
2. Run `make manifests generate` — regenerates CRDs, RBAC, DeepCopy
3. Run `make verify-diff` — ensure generated files are committed
4. If adding validation, update the webhook in `api/v1beta1/clusterpodplacementconfig_webhook.go`

### Add a new label or annotation

1. Add constant to `pkg/utils/const.go` (follow existing `multiarch.openshift.io/` prefix pattern)
2. Update usages in `internal/controller/podplacement/pod_model.go`
3. Update RBAC markers if the label affects cluster-scoped resources

### Modify pod placement logic

1. Core logic lives in `internal/controller/podplacement/pod_model.go`
2. Image inspection in `pkg/image/inspector.go`
3. Webhook gate logic in `scheduling_gate_mutating_webhook.go`
4. Test with the fluent builders in `pkg/testing/builder/`

### Update operator-deployed resources

1. Modify resource construction in `clusterpodplacementconfig_controller.go` (`reconcile()`, lines 746-863)
2. Resources are applied via `utils.ApplyResources()` — SSA with owner references
3. Update RBAC markers (comment annotations above the reconciler) for any new resource types
4. Run `make manifests` to regenerate RBAC

### Update vendored dependencies

```bash
# Edit go.mod, then:
make vendor       # Runs hack/go-mod.sh — tidies and vendors
make verify-diff  # Ensure vendor changes are committed
```

**Vendoring is mandatory** — `GOFLAGS=-mod=vendor` is exported in the Makefile (line 111-112).

## Bundle and Catalog

```bash
make bundle VERSION=<ver>         # Generate OLM bundle manifests
make bundle-verify                # Verify bundle generation is deterministic
make bundle-build BUNDLE_IMG=<img> # Build bundle image
make bundle-push BUNDLE_IMG=<img>  # Push bundle image
make catalog-build CATALOG_IMG=<img> # Build catalog image
make catalog-push CATALOG_IMG=<img>  # Push catalog image
```

**Builder preservation:** `bundle.Dockerfile` is the source of truth for the builder stage, including its base image and operator image digest. `make bundle` snapshots it before SDK generation, then `hack/patch-bundle-dockerfile.sh` restores the builder stage and global declarations before the first `FROM` (including `ARG`s). Konflux-nudged values remain unchanged; SDK metadata/core labels and custom labels still refresh, and bundle COPY instructions use `--from=builder`. Change builder instructions in `bundle.Dockerfile`, not in the patch script.

A named `AS builder` stage is required (case-insensitive); `FROM builder` alone names an image, not a stage. Missing builder alias causes `make bundle` to fail before generators run, without changing generated files.

### Use a custom operator image locally

Pass the same `IMG` to generation and build:

```bash
make bundle IMG=quay.io/your-user/operator:dev
make bundle-build IMG=quay.io/your-user/operator:dev \
  BUNDLE_IMG=quay.io/your-user/operator-bundle:dev
```

`make bundle IMG=...` updates operator image references in generated manifests and the image annotation in `config/manager`; it does not change the preserved Dockerfile's `ARG IMG` default. `make bundle-build` passes Makefile `IMG` explicitly as a build argument, overriding that Dockerfile default. `BUNDLE_IMG` names the output bundle image, not the operator image.

`ORIGINAL_IMG` is a Dockerfile build argument identifying the image reference to replace, not a Makefile override. To replace references at build time without regenerating manifests, use the container builder directly:

```bash
podman build -f bundle.Dockerfile \
  --build-arg ORIGINAL_IMG=registry.ci.openshift.org/origin/multiarch-tuning-operator:main \
  --build-arg IMG=quay.io/your-user/operator:dev \
  -t quay.io/your-user/operator-bundle:dev .
```

If manifests already contain the custom image, build-time replacement skips when `ORIGINAL_IMG` is absent. Setting `make bundle ORIGINAL_IMG=...` has no effect.

**Bundle verify** (`make bundle-verify`) regenerates the bundle and runs `verify-diff` to ensure deterministic output. It preserves `createdAt` timestamps in CSV files. Run with committed generated files and a clean working tree; intentional custom-image changes will otherwise appear as differences.

## Deployment

```bash
make install      # Install CRDs into cluster
make deploy IMG=<img>  # Deploy operator
make undeploy     # Remove operator
make uninstall    # Remove CRDs
```

After deploying, create the singleton CR to activate pod placement:

```yaml
apiVersion: multiarch.openshift.io/v1beta1
kind: ClusterPodPlacementConfig
metadata:
  name: cluster
spec:
  logVerbosityLevel: Normal
  namespaceSelector:
    matchExpressions:
      - key: multiarch.openshift.io/exclude-pod-placement
        operator: DoesNotExist
```

## Environment Configuration

Create a `.env` file (see `dotenv.example`):

| Variable | Effect |
|----------|--------|
| `NO_DOCKER=1` | Run targets that use `DOCKER_CMD` locally |
| `FORCE_DOCKER=1` | Force Docker instead of Podman |
| `BUILD_IMAGE=<img>` | Override builder image (default: `ubi9/go-toolset:1.26`) |
| `RUNTIME_IMAGE=<img>` | Override runtime base image, without a package manager (default: `ubi9/ubi-micro:latest`) |
| `RUNTIME_TOOLS_IMAGE=<img>` | Override the image whose `dnf` installs the runtime packages into the runtime base; not shipped (default: `ubi9/ubi:latest`) |

## Key Makefile Variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `VERSION` | `1.3.4` | Operator version |
| `IMAGE_TAG_BASE` | `registry.ci.openshift.org/origin/multiarch-tuning-operator` | Image registry base |
| `GOLINT_VERSION` | `v2.15.0` | golangci-lint version |
| `CONTROLLER_TOOLS_VERSION` | `v0.21.0` | controller-gen version |
| `OPERATOR_SDK_VERSION` | `v1.42.3` | operator-sdk version |
| `KUSTOMIZE_VERSION` | `v5.8.1` | kustomize version |

## Metrics and Debugging

All components expose Prometheus metrics at `:8080/metrics`. See [docs/metrics.md](../docs/metrics.md) for the full metric list and example queries.

**Health probes:** `:8081/healthz` (liveness), `:8081/readyz` (readiness).

**TLS certs directory:** `/var/run/manager/tls` (`cmd/main.go:351`).

## Common Mistakes

1. **Forgetting `make manifests` after RBAC marker changes** — markers in controller comments generate `config/rbac/role.yaml`
2. **Editing CRDs in `bundle/` directly** — always edit API types in `api/v1beta1/`, then `make manifests && make bundle`
3. **Assuming `openshift-*` namespaces are excluded** — they require explicit `namespaceSelector` configuration
4. **Running tests without gpgme** — image inspection tests fail without `gpgme-devel` installed (or use `NO_DOCKER=0` to run in container)
5. **Using `--depth 1` clone** — vendoring and CI require full git history

## OCP Release Process

See [docs/ocp-release.md](../docs/ocp-release.md) for the complete downstream release workflow including Konflux integration, FBC publishing, and development stream branching.

## Platform Documentation

For generic OpenShift development conventions: [openshift/enhancements](https://github.com/openshift/enhancements) — `dev-guide/`, `guidelines/`, `CONVENTIONS.md`

## SME Review Recommended

- Konflux pipeline configuration specifics for this operator
- Non-OCP deployment flow (MTO-0003 Phase 1 in progress; see [docs/support-non-okd.md](../docs/support-non-okd.md))
