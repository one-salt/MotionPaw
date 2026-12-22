"""Repair pinned offline models only during setup."""

from urllib.request import urlopen

from motionpaw import hands, media


def repair(model):
    path = model.MODEL
    try:
        media.model_bytes(path, model.SHA256)
    except (OSError, ValueError):
        path.parent.mkdir(exist_ok=True)
        temp = path.with_suffix(".part")
        with urlopen(model.URL, timeout=120) as response:
            temp.write_bytes(response.read())
        media.model_bytes(temp, model.SHA256)
        temp.replace(path)
    print(path.name, "| SHA-256 OK")


if __name__ == "__main__":
    for model in (media, hands):
        repair(model)
