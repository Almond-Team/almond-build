import os


project = "Almond Build projection qualification"
release = "0.1.0"
extensions = ["breathe"]
breathe_projects = {"projection": os.environ["ALMOND_DOXYGEN_XML"]}
breathe_default_project = "projection"
primary_domain = "cpp"
nitpick_ignore = [
    ("cpp:identifier", "almond"),
    ("cpp:identifier", "almond::qualification"),
]
