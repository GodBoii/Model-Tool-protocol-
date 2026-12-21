[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "{{PROJECT_NAME}}"
version = "0.1.0"
description = "A local MTP tool-plan example"
readme = "README.md"
requires-python = ">=3.11"
dependencies = ["mtpx"]

[tool.setuptools]
py-modules = ["app"]
