def publish(context):
    source, = context["inputs"]
    output = context["output"]
    (output / "manifest.txt").write_text(source.read_text() + context["profile"], encoding="utf-8")
    (output / "scratch.txt").write_text("private scratch", encoding="utf-8")
