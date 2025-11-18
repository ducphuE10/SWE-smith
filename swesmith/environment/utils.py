import os
from pathlib import Path
from swebench.harness.docker_utils import copy_to_container, exec_run_with_timeout


def is_shebang_script(cmd_file: str) -> bool:
        """
        Checks if the given file starts with a shebang (#!).

        Args:
            cmd_file: Path to the command file.

        Returns:
            True if the file starts with a shebang, False otherwise.
        """
        with open(cmd_file, "r") as file:
            first_line = file.readline().strip()
        return first_line.startswith("#!")

def add_commands_to_container(container, cmd_files: list[str]):
    """
    Adds command files to the environment by parsing them,
    copying them to the Docker container, and making them executable or sourced.

    Args:
        cmd_files: List of paths to command files.
    """
    for cmd_file in cmd_files:
        cmd_file = Path(cmd_file)
        # Determine the file extension
        _, ext = os.path.splitext(cmd_file)

        # Get the base name of the command file
        cmd_name = os.path.basename(cmd_file)

        if ext == ".py" or is_shebang_script(cmd_file):
            # Python script or shebang script: copy, strip .py extension if applicable
            if ext == ".py":
                container_cmd_name = cmd_name[:-3]  # Remove .py extension
            else:
                container_cmd_name = cmd_name
            container_path = f"/usr/local/bin/{container_cmd_name}"
            copy_to_container(container, cmd_file, Path(container_path))
            exec_run_with_timeout(container, f"chmod +x {container_path}")

        elif ext == ".sh":
            # Bash script ending with .sh: copy, chmod, and source it
            container_cmd_name = cmd_name
            container_path = f"/usr/local/bin/{container_cmd_name}"
            copy_to_container(container, cmd_file, Path(container_path))
            # self.runtime.run(f"chmod +x {container_path}")
            # Source the script inside the container
            exec_run_with_timeout(container, f"bash -c 'source {container_path}'")

        else:
            # Bash script without shebang: copy, chmod, and source it
            container_cmd_name = cmd_name
            container_path = f"/usr/local/bin/{container_cmd_name}"
            copy_to_container(container, cmd_file, Path(container_path))
            exec_run_with_timeout(container, f"chmod +x {container_path}")
            # Source the script inside the container
            exec_run_with_timeout(container, f"bash -c 'source {container_path}'")