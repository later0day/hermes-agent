# Dashboard compilation consumes prepared icons; no npm lifecycle preparation.
{ callPackage, hermesNpmLib, generatedIcons, ... }:
let
  documentation = callPackage ./documentation.nix { nodejs = hermesNpmLib.nodejs; };
in
hermesNpmLib.buildPnpmPackage {
  dirs = [
    "web"
    "apps/shared"
    "scripts/build/web.mjs"
    "scripts/build/freshness.mjs"
    "scripts/build/frontend-common.mjs"
  ];

  doCheck = false;
  passthru.documentation = documentation;

  buildPhase = ''
    runHook preBuild
    node scripts/build/web.mjs --source "$PWD" --icons ${generatedIcons} --documentation ${documentation} --out "$TMPDIR/web-product"
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p $out
    cp -r "$TMPDIR/web-product/." $out/
    runHook postInstall
  '';
}
