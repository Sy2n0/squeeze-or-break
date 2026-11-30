#!/bin/sh
# Print the lines of headroom-ai 0.45.0 that the documentation cites, from the package installed in the Headroom
# image (the wheel is pinned by sha256 in docker/tools/headroom/requirements.txt). Run with no network:
#   docker run --rm --network none -v "$PWD:/work" -w /work sob-tool-headroom:<tag> sh evidence/headroom-source/excerpts.sh
# For each file: its RECORD line (path and sha256 as installed by pip), then the cited lines with line numbers.
SP=/opt/headroom/lib/python3.13/site-packages
/opt/headroom/bin/python -c "import importlib.metadata as m; print('headroom-ai', m.version('headroom-ai'))"
show() {
  echo; echo "== headroom/$1 lines $2-$3"
  grep "^headroom/$1," "$SP"/headroom_ai-*.dist-info/RECORD
  awk -v a="$2" -v b="$3" 'NR>=a && NR<=b {printf "%6d  %s\n", NR, $0}' "$SP/headroom/$1"
}
show onnx_runtime.py 70 80                 # pinned model revisions
show settings_store.py 64 76               # HEADROOM_MODE default "cache"
show cli/proxy.py 1588 1588                # savings profile default "coding"
show cli/proxy.py 1593 1597                # CCR: markers, injected retrieve tool
show transforms/content_router.py 5405 5413  # log text while Kompress is not ready
