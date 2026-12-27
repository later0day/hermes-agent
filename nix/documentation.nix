# The embedded docs have their own npm lock, outside the pnpm workspace.
{ lib, stdenv, fetchNpmDeps, autoPatchelfHook, nodejs }:
let
  source = lib.cleanSourceWith {
    src = ../apps/docs;
    filter = path: _type: !(builtins.elem (baseNameOf path) [ "node_modules" ".next" ".source" "out" ]);
  };
  dependencies = fetchNpmDeps {
    name = "hermes-documentation-npm-deps";
    src = lib.fileset.toSource {
      root = ../apps/docs;
      fileset = lib.fileset.unions [ ../apps/docs/package.json ../apps/docs/package-lock.json ];
    };
    hash = lib.fileContents ./documentation-deps-hash;
  };
in
stdenv.mkDerivation {
  pname = "hermes-documentation";
  version = "0.0.0";
  src = source;
  nativeBuildInputs = [ nodejs ] ++ lib.optionals stdenv.hostPlatform.isLinux [ autoPatchelfHook ];
  buildInputs = lib.optionals stdenv.hostPlatform.isLinux [ stdenv.cc.cc.lib ];
  passthru.npmDeps = dependencies;
  HERMES_DOCS_BASE_PATH = "/documentation";
  NEXT_PUBLIC_DOCS_BASE_PATH = "/documentation";
  NEXT_TELEMETRY_DISABLED = "1";
  NODE_OPTIONS = "--max-old-space-size=4096";

  buildPhase = ''
    runHook preBuild
    export RAYON_NUM_THREADS="$NIX_BUILD_CORES"
    cp -r ${dependencies} "$TMPDIR/npm-cache"
    chmod -R u+w "$TMPDIR/npm-cache"
    npm ci --offline --ignore-scripts --no-audit --no-fund --cache "$TMPDIR/npm-cache"
    patchShebangs node_modules
    ${lib.optionalString stdenv.hostPlatform.isLinux "autoPatchelf node_modules"}
    npm run build
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p "$out"
    cp -r out/. "$out/"
    runHook postInstall
  '';
}
