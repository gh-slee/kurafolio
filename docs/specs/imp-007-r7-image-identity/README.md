# IMP-116: Local child image identity

This supplements the [frozen IMP-007 r7 bundle](../imp-007-r7/README.md). It
changes the meaning of the image digest fields, not their shape. The identity
is the local image `Id` returned by `docker image inspect`, stored as 64
lowercase hexadecimal characters without `sha256:`. The descriptor's
`execution_image_digest`, the wrapper profile's `image_digest`, the worker
context and launcher start message, and the readiness receipt's `image_digests`
use that value. The activation command checks the receipt against the profiles.

OPS-021 step 1 found that the classic Docker image store returned a config
digest as `Id` while the registry manifest digest appeared in `RepoDigests`.
Inspecting by that manifest digest did not find the image by ID; the old
launcher also refused the loopback registry reference's port. No registry is
needed with the local ID contract. On the containerd store, Docker can report a
manifest or index digest as `Id`; use the ID on the target engine rather than
assuming an ID is portable across stores. This contract does not establish
registry provenance.

Follow the [local build instructions](../../web-v2-import-worker.md#start-and-stop)
to provision the child from `Dockerfile`. The catalog proof, launcher and
readiness resolve the exact `sha256:<id>` locally and use that ID to create
containers. Missing or mismatched images are refused. Registry references and
tags cannot select a different image, and no child image is pulled. The runtime
profile and its digest stay unchanged.
