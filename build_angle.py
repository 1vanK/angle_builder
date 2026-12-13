import os
import platform
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path


# Запускает внешнюю команду, показывая прогресс в реальном времени
# * cwd - current working directory
# * env - переменные окружения
def run(cmd: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    command_str: str = " ".join(cmd) # Объединяем список строк в одну строку (через пробел)
    print(">> " + command_str, flush=True)
    subprocess.run(cmd, cwd=cwd, env=env, check=True) # Прерываем скрипт при ошибке


# Запускает внешнюю команду и получает её вывод
def get_output(cmd: list[str], cwd: Path | None = None) -> str:
    result: subprocess.CompletedProcess[str] = subprocess.run(cmd, cwd=cwd, capture_output=True,
                                                              text=True, check=True)
    return result.stdout.strip()


# Возвращает путь к vswhere.exe (например c:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe).
# vswhere.exe ищет путь к установленному VS
def find_vswhere() -> Path:
    # Читаем переменную окружения %ProgramFiles(x86)%
    program_files_x86: str = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")

    ret: Path = Path(program_files_x86) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if not ret.exists():
        raise FileNotFoundError(f"vswhere.exe not found: {ret}")

    return ret


# Возвращает путь к VS (например C:\Program Files\Microsoft Visual Studio\2022\Community)
def get_vs_install_path() -> Path:
    vswhere: Path = find_vswhere()

    path_str: str = get_output([
        str(vswhere),
        "-latest",
        "-requires",
        "Microsoft.VisualStudio.Workload.NativeDesktop",
        "-property",
        "installationPath",
    ])

    if not path_str:
        raise RuntimeError("Visual Studio with C++ not found")

    return Path(path_str)


# Вырезает из файла angle/DEPS лишние зависимости, чтобы не качать много
# https://chromium.googlesource.com/angle/angle/+/main/DEPS
def filter_deps_file(deps_file: Path) -> None:
    # Загружаем файл как список строк
    src_lines: list[str] = deps_file.read_text(encoding="utf-8").splitlines(keepends=True)

    # Что будем убирать
    skip_prefixes: tuple[str, ...] = (
        "'third_party/catapult':",
        "'third_party/dawn':",
        "'third_party/llvm/src':",
        "'third_party/VK-GL-CTS/src':",
        "'third_party/SwiftShader':",
    )

    result_lines: list[str] = [] # Исправленный файл

    # Флаг, что мы должны пропустить строки до }, включительно
    #  'third_party/catapult': {
    #    'url': Var('chromium_git') + '/catapult.git' + '@' + Var('catapult_revision'),
    #    'condition': 'not build_with_chromium',
    #  },
    skipping: bool = False

    # Для каждой строки в файле
    for line in src_lines:
        if skipping:
            if line.strip().startswith("},"):
                skipping = False
            continue

        for prefix in skip_prefixes:
            if prefix in line: # Если повстречали лишнюю зависимость
                skipping = True
                break
        else:
            result_lines.append(line)

    deps_file.write_text("".join(result_lines), encoding="utf-8")


# Скачивает или обновляет репозиторий без истории (только последний коммит).
# Возвращает хэш последнего коммита
def sync_git_repo(repo_url: str, target_dir: Path, env: dict[str, str]) -> str:
    # Узнаём хэш последнего коммита
    commit_hash: str = get_output(["git", "ls-remote", repo_url, "HEAD"]).split()[0]

    if not target_dir.exists():
        run(["git", "init", str(target_dir)], env=env)
        run(["git", "-C", str(target_dir), "remote", "add", "origin", repo_url], env=env)

    run(["git", "-C", str(target_dir), "fetch", "--depth=1", "--no-recurse-submodules", "origin", commit_hash], env=env)
    run(["git", "-C", str(target_dir), "reset", "--hard", "FETCH_HEAD"], env=env)

    return commit_hash


def main() -> None:
    # Определяем текущую ОС
    is_windows: bool = (sys.platform == "win32")
    is_macos: bool = (sys.platform == "darwin")
    is_linux: bool = sys.platform.startswith("linux")

    platform_name: str # ОС
    arch: str # Архитектура процессора

    if is_windows:
        platform_name = "windows"
        arch = "x64"
    elif is_macos:
        platform_name = "macos"
        arch = "arm64"
    elif is_linux:
        platform_name = "linux"
        arch = "x64"
    else:
        raise RuntimeError(f"Неподдерживаемая ОС: {sys.platform}")

    work_dir: Path = Path.cwd() # Текущая папка
    depot_tools_dir: Path = work_dir / "depot_tools"
    angle_dir: Path = work_dir / "angle"

    # Копируем текущие переменные окружения
    env: dict[str, str] = os.environ.copy()
    # Модифицируем PATH для дочерних процессов (добавляем папку depot_tools)
    env["PATH"] = str(depot_tools_dir) + os.pathsep + env.get("PATH", "")

    if is_windows:
        env["DEPOT_TOOLS_WIN_TOOLCHAIN"] = "0"
        env["GYP_MSVS_OVERRIDE_PATH"] = str(get_vs_install_path())

    # Качаем репозитории
    sync_git_repo("https://chromium.googlesource.com/chromium/tools/depot_tools", depot_tools_dir, env)
    angle_commit_hash: str = sync_git_repo("https://chromium.googlesource.com/angle/angle", angle_dir, env)

    # Запускаем скрипт angle/scripts/bootstrap.py
    # https://chromium.googlesource.com/angle/angle/+/main/scripts/bootstrap.py
    run([sys.executable, "scripts/bootstrap.py"], cwd=angle_dir, env=env)

    # Вырезаем из angle/DEPS лишние зависимости
    filter_deps_file(angle_dir / "DEPS")

    # Качаем зависимости
    gclient_exe: Path = depot_tools_dir / ("gclient.bat" if is_windows else "gclient") # Это скрипт на питоне
    run([str(gclient_exe), "sync", "-f", "-D", "-R", "--no-history"], cwd=angle_dir, env=env)

    # Параметры для генератора сборочных файлов Ninja
    # https://chromium.googlesource.com/angle/angle/+/main/gni/angle.gni
    gn_args_list: list[str] = [
        f'target_cpu="{arch}"',
        "angle_build_all=false",
        "is_debug=false",
        "use_siso=false",
        "angle_has_frame_capture=false",
        "angle_use_custom_libvulkan=false",
        "angle_enable_gl=false",
        "angle_enable_vulkan=true",
        "angle_enable_d3d11=true"
        "angle_enable_wgpu=false",
        "angle_enable_swiftshader=false",
        "angle_enable_null=false",
    ]

    if is_windows:
        gn_args_list.append("angle_enable_d3d11=true")

    if is_macos:
        gn_args_list.append("angle_enable_metal=true")

    gn_args: str = " ".join(gn_args_list)

    # Статически линкуем vcredist
    if is_windows:
        build_gn: Path = angle_dir / "build" / "config" / "win" / "BUILD.gn"
        gn_text: str = build_gn.read_text(encoding="utf-8").replace("/MD", "/MT")
        build_gn.write_text(gn_text, encoding="utf-8")

    # Генерируем сборочные файлы для Ninja в папке build
    gn_exe: Path = depot_tools_dir / ("gn.bat" if is_windows else "gn")
    run([str(gn_exe), "gen", "../build", f"--args={gn_args}"], cwd=angle_dir, env=env)

    # Компилируем
    ninja_exe: Path = depot_tools_dir / ("autoninja.bat" if is_windows else "autoninja")
    run([str(ninja_exe), "--offline", "-C", "../build", "libEGL", "libGLESv2", "libGLESv1_CM"], cwd=angle_dir, env=env)

    # Собираем результат в кучу
    dist_dir: Path = work_dir / f"angle-{platform_name}-{arch}"
    if dist_dir.exists():
        shutil.rmtree(dist_dir)

    bin_dir: Path = dist_dir / "bin"
    lib_dir: Path = dist_dir / "lib"
    inc_dir: Path = dist_dir / "include"

    bin_dir.mkdir(parents=True)
    lib_dir.mkdir(parents=True)
    inc_dir.mkdir(parents=True)

    (dist_dir / "commit.txt").write_text(angle_commit_hash + "\n", encoding="utf-8")

    build_dir: Path = angle_dir / ".." / "build"
    if is_windows:
        for dll_name in ("d3dcompiler_47.dll", "libEGL.dll", "libGLESv1_CM.dll", "libGLESv2.dll"):
            src: Path = build_dir / dll_name
            if not src.exists():
                raise FileNotFoundError(f"File not found: {src}")
            shutil.copy2(src, bin_dir / dll_name)
        for lib_name in ("libEGL.dll.lib", "libGLESv1_CM.dll.lib", "libGLESv2.dll.lib"):
            src = build_dir / lib_name
            if not src.exists():
                raise FileNotFoundError(f"File not found: {src}")
            shutil.copy2(src, lib_dir / lib_name)
    elif is_macos:
        for dylib_name in ("libEGL.dylib", "libGLESv1_CM.dylib", "libGLESv2.dylib"):
            src = build_dir / dylib_name
            if not src.exists():
                raise FileNotFoundError(f"File not found: {src}")
            shutil.copy2(src, lib_dir / dylib_name)
    else:
        for so_name in ("libEGL.so", "libGLESv1_CM.so", "libGLESv2.so"):
            src = build_dir / so_name
            if not src.exists():
                raise FileNotFoundError(f"File not found: {src}")
            shutil.copy2(src, bin_dir / so_name)

    for header_folder in ("KHR", "EGL", "GLES", "GLES2", "GLES3"):
        src_inc: Path = angle_dir / "include" / header_folder
        if not src_inc.exists():
            raise FileNotFoundError(f"Folder not found: {src_inc}")
        shutil.copytree(src_inc, inc_dir / header_folder)

    zip_path: Path = work_dir / f"angle-{platform_name}-{arch}.zip"
    if zip_path.exists():
        zip_path.unlink()

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(dist_dir.rglob("*")):
            if file_path.is_file():
                zf.write(file_path, arcname=file_path.relative_to(dist_dir))

    print(f"Ready: {zip_path}", flush=True)


if __name__ == "__main__":
    main()
