"""The game installation selected by this copy of the local server."""
import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parent
NATIVE_GAME_ROOT = Path("C:/BattleNations")
GAME_ALIAS = Path(os.environ.get("Z2BN_GAME_ALIAS", NATIVE_GAME_ROOT))


def state_directory(project=ROOT):
    override = os.environ.get("Z2BN_SAVE_DIR") if project == ROOT else None
    return Path(override) if override else project/"local"


def client_directory(project=ROOT):
    if project == ROOT and os.environ.get("Z2BN_CLIENT_DIR"):
        return Path(os.environ["Z2BN_CLIENT_DIR"])
    try:
        path = (state_directory(project)/"client-location.txt").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return project/"client"
    if path == "client":
        return project/"client"
    if not Path(path).is_absolute():
        raise ValueError("客户端路径记录无效，请重新运行准备客户端。")
    return Path(path)


def path_id(directory):
    return hashlib.sha256(os.path.normcase(str(directory.resolve())).encode()).hexdigest()


def bind_native_game(root=None):
    """4.7.1 always reads its assets and Z2 cache from the compiled-in Windows path."""
    root = NATIVE_GAME_ROOT if root is None else root
    selected = client_directory()
    if root.is_dir() and root.resolve() != selected.resolve():
        os.environ["Z2BN_CLIENT_DIR"] = str(root.resolve())
        from setup_client import setup
        setup(root, alias=root)


def remember_client(client, project=ROOT):
    # The EXE supplies its client explicitly. Leave the source launcher's location intact.
    if project == ROOT and os.environ.get("Z2BN_CLIENT_DIR"):
        return
    state = state_directory(project)
    state.mkdir(exist_ok=True)
    value = "client" if (project/"client").resolve() == client.resolve() else str(client.resolve())
    with NamedTemporaryFile(mode="w", dir=state, encoding="utf-8", delete=False) as temp:
        temp.write(value)
    try:
        os.replace(temp.name, state/"client-location.txt")
    finally:
        Path(temp.name).unlink(missing_ok=True)


def backup_directory(client, project=ROOT):
    state = state_directory(project)
    if client.resolve() == (project/"client").resolve() or client.resolve() == (state.parent/"client").resolve():
        return state
    identity = os.path.normcase(str(client.resolve())).encode("utf-8")
    return state/"installation-backups"/hashlib.sha256(identity).hexdigest()[:16]
