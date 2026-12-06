#!/usr/bin/env python3
"""openPR06: r_postAA (SMAA 1x) runs in the renderer after the game's view.

openQ4 schedules its SMAA passes from its game library; PREY's game renders
its view with one RenderScene call and never asks for them, so the renderer
runs them itself (idRenderSystemLocal::ApplyScenePostAA). This pins the hook,
its guards, the pass order, the presets openQ4 uses, the material precache and
the targets' teardown. Static: reads the sources and content only.
"""
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")


def body(text: str, signature: str) -> str:
    start = text.index(signature)
    brace = text.index("{", start)
    depth = 0
    for i in range(brace, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    raise ValueError(signature)


def main() -> int:
    failures = []

    def require(condition: bool, message: str) -> None:
        if not condition:
            failures.append(message)

    world = read("src/renderer/RenderWorld.cpp")
    system = read("src/renderer/RenderSystem.cpp")
    init = read("src/renderer/RenderSystem_init.cpp")
    header = read("src/renderer/tr_local.h")
    materials = read("content/basepr/pak0/materials/postprocess_openq4.mtr")

    # the hook: after the view and its resolution-scale crop, before any later 2D
    scene = body(world, "void idRenderWorldLocal::RenderScene( const renderView_t *renderView, int renderFlags )")
    hook = scene.find("tr.ApplyScenePostAA( parms->renderView, renderFlags );")
    require(hook >= 0, "RenderScene does not run ApplyScenePostAA")
    require(scene.find("tr.PopSceneResolutionScale();", scene.find("R_RenderView( parms );")) < hook,
            "ApplyScenePostAA must run after the view's resolution-scale crop is popped")
    require(hook < scene.rfind("tr.guiModel->Clear();"), "ApplyScenePostAA must run before RenderScene returns to 2D")
    require("if ( !independent ) {\n\t\ttr.ApplyScenePostAA(" in scene, "an independent view must not be antialiased")

    for declaration in ("void					ApplyScenePostAA( const renderView_t &renderView, int renderFlags );",
                        "void					ShutdownScenePostAA( void );"):
        require(declaration in header, f"tr_local.h lacks {declaration.split('(')[0].split()[-1]}")

    # guards: only a full-window game view, never what owns its own pixels
    wanted = body(system, "bool idRenderSystemLocal::ScenePostAAWanted(")
    for token, reason in [
        ("mode < 1 || mode > 4", "r_postAA outside 1..4 runs nothing"),
        ("RF_INDEPENDENT_VIEW", "independent views"),
        ("guiRecursionLevel > 0", "GUI model windows"),
        ("RENDERER_CONTEXT_PROFILE_ES", "OpenGL ES"),
        ("vrFrame.active", "VR frames"),
        ("desktopStereoLayout != STEREO3D_OFF", "desktop stereo"),
        ("currentRenderCrop != 0 || activeRenderTexture != NULL", "game crops and render textures"),
        ("tiledViewport[0] != tiledWindow[0]", "captures of another size than the window"),
        ("session->writeDemo != NULL", "render demo recording"),
        ("R_TemporalPresentation_TemporalAARequested()", "frames temporal AA resolves"),
        ("fullViewport.x2 >= renderCrops[0].width - 1", "views that do not fill the window"),
    ]:
        require(token in wanted, f"ScenePostAAWanted does not exclude {reason}")

    # the passes, in openQ4's order and resources
    apply = body(system, "void idRenderSystemLocal::ApplyScenePostAA(")
    order = [
        'CaptureRenderToImage( "_postProcessAlbedo2" );',
        "SetPostProcessSourceColorSpace( idVec4( 0.0f, 2.2f, 0.0f, 0.0f ) );",
        "SetPostProcessSMAAQuality( R_ScenePostAAQuality( r_postAA.GetInteger() ) );",
        "SetPostProcessSourceSize( width, height );",
        # openQ4's ping-pong (FPS-08): edges into Albedo0, weights into Albedo1
        "BindRenderTexture( scenePostAATargets[0], NULL );",
        "edgeMaterial );",
        "BindRenderTexture( scenePostAATargets[1], NULL );",
        "weightsMaterial );",
        "BindRenderTexture( NULL, NULL );",
        "ClearRenderTarget( false, true, 1.0f, 0.0f, 0.0f, 0.0f );",
        "blendMaterial );",
        "guiModel->EmitFullScreen();",
        "SetUseUIViewportFor2D( previousUIViewport );",
    ]
    position = -1
    for step in order:
        found = apply.find(step, position + 1)
        require(found > position, f"ApplyScenePostAA is missing or reorders: {step}")
        position = max(position, found)
    require("SetUseUIViewportFor2D( false );" in apply, "the passes must cover their whole target")
    require('va( "_postProcessAlbedo%d", i )' in body(system, "bool idRenderSystemLocal::EnsureScenePostAATargets("),
            "the targets must carry the image names the SMAA materials sample")

    # openQ4's presets (src/game/Game_render.cpp there, PostAASMAAQualityPreset)
    quality = body(system, "static idVec4 R_ScenePostAAQuality( const int mode )")
    for vector in ("idVec4( 0.0f, 0.10f, 16.0f, 2.0f )", "idVec4( 0.0f, 0.05f, 32.0f, 2.0f )",
                   "idVec4( 1.0f, 0.10f, 16.0f, 2.0f )", "idVec4( 0.0f, 0.10f, 8.0f, 2.0f )"):
        require(vector in quality, f"R_ScenePostAAQuality lacks openQ4's preset {vector}")

    # the materials it draws, precached before the precache window closes
    init_materials = body(init, "void R_InitMaterials( void )")
    for name, sampled in (("postprocess/smaa_edge", "_postProcessAlbedo2"),
                          ("postprocess/smaa_weights", "_postProcessAlbedo0"),
                          ("postprocess/smaa_blend", "_postProcessAlbedo1")):
        require(f'declManager->FindMaterial( "{name}", false );' in init_materials, f"R_InitMaterials does not precache {name}")
        block = re.search(r"^" + re.escape(name) + r"\s*\{(.*?)^\}", materials, re.S | re.M)
        require(block is not None and sampled in block.group(1), f"{name} no longer samples {sampled}")

    # the targets go with the other render-target owners
    require("tr.ShutdownScenePostAA();" in body(init, "static void R_ShutdownRenderTargetsBeforeImagePurge( void )"),
            "R_ShutdownRenderTargetsBeforeImagePurge does not release the post AA targets")
    require("ShutdownScenePostAA();" in body(init, "void idRenderSystemLocal::Shutdown( void )"),
            "Shutdown does not release the post AA targets")

    for failure in failures:
        print("FAILED:", failure)
    print("renderer_scene_post_aa_contract:", "ok" if not failures else f"{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
