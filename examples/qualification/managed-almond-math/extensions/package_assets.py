def install_notes(context):
    source, = context["inputs"]
    relative, = context["outputs"]
    destination = context["output"] / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(source.read_bytes())
