"""Explicit local file access for automation; roots are fixed at server startup."""
from pathlib import Path


class FileScope:
    def __init__(self, read_roots, write_roots):
        self.write_roots = tuple(self._absolute(path) for path in write_roots)
        self.read_roots = tuple(dict.fromkeys(
            [*(self._absolute(path) for path in read_roots), *self.write_roots]))
        if not self.write_roots:
            raise ValueError("At least one explicit write root is required for project and job storage.")
        if any(not path.is_dir() for path in self.read_roots):
            raise ValueError("Access roots must be existing directories.")

    @staticmethod
    def _absolute(path):
        if not isinstance(path, (str, Path)) or not str(path).strip():
            raise ValueError("Choose a non-empty absolute path.")
        path = Path(path).expanduser()
        if not path.is_absolute():
            raise ValueError("Automation paths must be absolute.")
        return path.resolve()

    def _check(self, path, roots, mode):
        resolved = self._absolute(path)
        if not any(resolved.is_relative_to(root) for root in roots):
            raise PermissionError(f"Path is outside the configured {mode} roots: {path}")
        return resolved

    def read(self, path):
        return self._check(path, self.read_roots, "read")

    def write(self, path):
        return self._check(path, self.write_roots, "write")

    def project(self, project):
        if project.input_folder:
            self.read(project.input_folder)
        if project.output_folder:
            self.write(project.output_folder)
        for variant in project.variants:
            if variant.state and variant.state.output_folder:
                self.write(variant.state.output_folder)
        refs = project.known_refs()
        for ref in refs:
            self.read(ref.directory)

    def scan(self, project):
        """Check symlinks before the existing shallow scanner traverses folders."""
        self.project(project)
        folders = set()
        if project.input_folder:
            root = self.read(project.input_folder)
            folders.add(root)
            if root.is_dir():
                for entry in root.iterdir():
                    resolved = self.read(entry)
                    if resolved.is_dir():
                        folders.add(resolved)
        refs = project.known_refs()
        folders.update(self.read(ref.directory) for ref in refs)
        for folder in folders:
            if folder.is_dir():
                for entry in folder.iterdir():
                    self.read(entry)

    def sequences(self, sequences):
        for sequence in sequences:
            self.read(sequence.directory)
            for frame in sequence.frames:
                self.read(frame)
