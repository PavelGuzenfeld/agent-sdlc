from arm_driver import MEASURED_WINDOW, drive_arm

FETCH_SHIM = '#!/bin/sh\nwhile [ $# -gt 0 ]; do [ "$1" = -o ] && echo x > "$2"; shift; done\n'
CONVERT_SHIM = """#!/bin/sh
for arg; do
    case $arg in
    *:/out) out=${arg%:/out} ;;
    /out/*) name=${arg#/out/} ;;
    esac
done
[ -d "$out" ] && echo x > "$out/$name"
"""


def test_a_work_directory_that_does_not_exist_is_created_and_receives_the_log(tmp_path):
    work = tmp_path / "new" / "work"
    run = drive_arm(tmp_path, MEASURED_WINDOW, work)
    assert run.returncode == 0, run.stderr
    assert "@@ arm=fake mode=realtime repeat=1" in (work / "arm.log").read_text()


def test_a_clip_directory_that_does_not_exist_is_created(tmp_path):
    shims = tmp_path / "shims"
    shims.mkdir()
    for name, body in {"curl": FETCH_SHIM, "docker": CONVERT_SHIM}.items():
        (shims / name).write_text(body)
        (shims / name).chmod(0o755)
    work, clip = tmp_path / "work", tmp_path / "clips" / "clip.mp4"
    work.mkdir()
    run = drive_arm(tmp_path, MEASURED_WINDOW, work, CLIP=str(clip), PATH=f"{shims}:/usr/bin:/bin")
    assert run.returncode == 0, run.stderr
    assert clip.exists()
