"""
Interactive execution environment for SWE-smith.

This module provides an environment where agents can interactively modify code,
run commands, and receive rewards based on test results.
"""

import os
import docker
import json
import traceback

from abc import ABC, abstractmethod
from dataclasses import dataclass
from docker.models.containers import Container
from logging import Logger
from pathlib import Path
from typing import Any

from swebench.harness.constants import (
    DOCKER_USER,
    DOCKER_WORKDIR,
    KEY_INSTANCE_ID,
    LOG_INSTANCE,
    UTF8,
)
from swebench.harness.docker_build import setup_logger
from swebench.harness.docker_utils import (
    cleanup_container,
    exec_run_with_timeout,
)
import swesmith
from swesmith.harness.grading import get_eval_report
from swesmith.profiles import registry
from swesmith.environment import tools as swesmith_tools
from .utils import add_commands_to_container



TOOL_COMMAND_PATH = os.path.dirname(swesmith_tools.__file__)
SWESMITH_TOOL_COMMAND_FILES = [
    os.path.join(TOOL_COMMAND_PATH, "file_editor.py"),
    os.path.join(TOOL_COMMAND_PATH, "search.py"),
    os.path.join(TOOL_COMMAND_PATH, "execute_bash.py"),
    os.path.join(TOOL_COMMAND_PATH, "finish.py"),
]

class BaseEnvironment(ABC):
    """Base class for all environments."""

    @abstractmethod
    def reset(self):
        """Resets the environment to an initial internal state, returning an initial observation and info.

        Returns:
            observation (ObservationType): the initial observation of the environment.
            info (dict): contains auxiliary diagnostic information.
        """
        pass

    @abstractmethod
    def step(self, cmd: str, timeout: int):
        """Run one timestep of the environment's dynamics using the agent actions.

        Args:
            cmd (str): a command to run in container bash shell.
            timeout (int): the timeout for the action.

        Returns:
            output (str): the output of the command.
            terminated (bool): Whether the agent reaches the terminal state
            truncated (bool): Whether the truncation condition outside the scope of the MDP is satisfied.
                Typically, this is a timelimit, but could also be used to indicate an agent physically going out of bounds.
        """
        pass

    @abstractmethod
    def step_with_patch(self, patch: str):
        """Apply a complete patch in one step (original evaluation logic).

        Args:
            patch (str): unified diff patch to apply

        Returns:
            output (str): the output of the patch application.
            terminated (bool): Whether the agent reaches the terminal state
            truncated (bool): Whether patch application failed.
        """
        pass

    @abstractmethod
    def compute_reward(self) -> float:
        """Compute the reward for the current state."""
        # After many steps, run the tests and compute the reward.
        pass

    @abstractmethod
    def close(self):
        """Close the environment."""
        pass


@dataclass
class SWESmithEnvironment(BaseEnvironment):
    """
    Interactive execution environment for SWE-smith tasks.

    This environment allows agents to:
    - Execute bash commands in a Docker container
    - Modify files in the repository
    - Run tests and receive rewards based on test results

    The environment follows the gymnasium-style API:
    1. reset() - Initialize environment with a task instance
    2. step(cmd) - Execute commands interactively
    3. compute_reward() - Calculate reward based on test results
    4. close() - Clean up resources
    """

    instance: dict
    run_id: str
    log_dir: Path
    max_steps: int = 100
    timeout_per_step: int = 30
    f2p_only: bool = False

    # Internal state
    container: Container | None = None
    client: docker.DockerClient | None = None
    logger: Logger | None = None
    step_count: int = 0
    command_history: list[dict] = None

    def __post_init__(self):
        """Initialize internal state."""
        if self.command_history is None:
            self.command_history = []

    def reset(self) -> tuple[str, dict]:
        """
        Reset the environment to initial state.

        Returns:
            observation (str): Initial observation containing task information
            info (dict): Auxiliary information including:
                - instance_id: The task instance ID
                - repo: Repository name
                - commit: Git commit hash
                - problem_statement: Description of the bug/issue
                - hints: Optional hints for the task
        """
        # Clean up previous container if exists
        if self.container is not None:
            self.close()

        instance_id = self.instance[KEY_INSTANCE_ID]
        self.step_count = 0
        self.command_history = []

        # Setup logging
        log_path = self.log_dir / self.run_id / instance_id
        log_path.mkdir(parents=True, exist_ok=True)
        log_file = log_path / LOG_INSTANCE
        
        import random
        container_name = f"swesmith.env.{self.run_id}.{instance_id}.{random.randint(1000, 9999)}"
        self.logger = setup_logger(container_name, log_file)

        # Get repository profile
        rp = registry.get_from_inst(self.instance)

        try:
            # Initialize Docker client
            self.client = docker.from_env()

            # Pull image if it doesn't exist
            self.logger.info(f"Checking image: {rp.image_name}")
            try:
                self.client.images.get(rp.image_name)
                self.logger.info(f"Image {rp.image_name} already exists")
            except docker.errors.ImageNotFound:
                self.logger.info(f"Pulling image: {rp.image_name}")
                rp.pull_image()

            # Create container
            self.logger.info(f"Creating container: {container_name}")
            self.container = self.client.containers.create(
                image=rp.image_name,
                name=container_name,
                user=DOCKER_USER,
                detach=True,
                command="tail -f /dev/null",
                platform="linux/x86_64",
                mem_limit="10g",
            )
            self.container.start()
            self.logger.info(f"Container {container_name} started")

            # Checkout to the bug state (HEAD~1 to include F2P tests)
            commit = instance_id
            self.logger.info(f"Checking out commit {commit}")
            self.container.exec_run("git fetch", workdir=DOCKER_WORKDIR, user=DOCKER_USER)
            val = self.container.exec_run(
                f"git checkout {commit}", workdir=DOCKER_WORKDIR, user=DOCKER_USER
            )
            if val.exit_code != 0:
                raise RuntimeError(f"Failed to checkout {commit}: {val.output.decode(UTF8)}")

            # Checkout to HEAD~1 to bring F2P tests back
            val = self.container.exec_run(
                "git checkout HEAD~1", workdir=DOCKER_WORKDIR, user=DOCKER_USER
            )
            if val.exit_code != 0:
                raise RuntimeError(f"Failed to checkout HEAD~1: {val.output.decode(UTF8)}")

            # Add commands to container
            add_commands_to_container(self.container, SWESMITH_TOOL_COMMAND_FILES)
            self.logger.info(f"Added {len(SWESMITH_TOOL_COMMAND_FILES)} commands to container")
            self.logger.info(f"Commands: {SWESMITH_TOOL_COMMAND_FILES}")

            self.logger.info("Environment reset complete")

            # Construct initial observation
            observation = self._get_initial_observation()

            # Construct info dict
            info = {
                "instance_id": instance_id,
                "repo": self.instance.get("repo", ""),
                "commit": commit,
                "problem_statement": self.instance.get("problem_statement", ""),
                "hints": self.instance.get("hints", ""),
                "base_commit": self.instance.get("base_commit", ""),
                "test_files": rp.get_test_files(self.instance),
                "container_name": container_name,
            }

            return observation, info

        except Exception as e:
            error_msg = f"Error resetting environment: {e}\n{traceback.format_exc()}"
            self.logger.error(error_msg)
            self.close()
            raise RuntimeError(error_msg)

    def step_with_patch(self, patch: str) -> tuple[str, bool, bool]:
        """
        Apply a complete patch to the repository (original evaluation logic).

        This is useful when you have a complete patch and want to apply it in one step,
        rather than executing individual commands. Uses the same patch application
        strategy as the standard evaluation harness.

        Args:
            patch (str): Unified diff patch to apply

        Returns:
            output (str): Patch application output
            terminated (bool): Always False (doesn't count as termination)
            truncated (bool): Whether patch application failed

        Example:
            ```python
            patch = '''
            diff --git a/src/file.py b/src/file.py
            --- a/src/file.py
            +++ b/src/file.py
            @@ -1,3 +1,3 @@
            -def buggy():
            +def fixed():
                 pass
            '''
            output, terminated, truncated = env.step_with_patch(patch)
            ```
        """
        if self.container is None:
            raise RuntimeError("Environment not initialized. Call reset() first.")

        self.step_count += 1
        self.logger.info(f"Step {self.step_count}: Applying patch")

        instance_id = self.instance[KEY_INSTANCE_ID]
        log_path = self.log_dir / self.run_id / instance_id

        try:
            from unidiff import PatchSet
            from swesmith.harness.utils import _apply_patch

            # Reset changed files to clean state
            changed_files = " ".join([x.path for x in PatchSet(patch)])
            self.container.exec_run(
                f"git checkout -- {changed_files}",
                workdir=DOCKER_WORKDIR,
                user=DOCKER_USER,
            )

            # Write patch to file and copy to container
            patch_file = log_path / f"patch_step_{self.step_count}.diff"
            patch_file.write_text(patch)

            from swebench.harness.docker_utils import copy_to_container
            from swebench.harness.constants import DOCKER_PATCH
            copy_to_container(self.container, patch_file, Path(DOCKER_PATCH))

            # Apply patch using standard strategies
            _apply_patch(instance_id, self.container, self.logger, is_gold=False)

            # Get repository profile to revert test files
            rp = registry.get_from_inst(self.instance)
            f2p_files, p2p_files = rp.get_test_files(self.instance)
            test_files = " ".join(f2p_files + p2p_files)
            if test_files:
                self.container.exec_run(
                    f"git checkout -- {test_files}",
                    workdir=DOCKER_WORKDIR,
                    user=DOCKER_USER,
                )
                self.logger.info(f"Reverted test files: {test_files}")

            output = f"Patch applied successfully to: {changed_files}"
            truncated = False

            self.command_history.append({
                "step": self.step_count,
                "type": "patch",
                "patch_length": len(patch),
                "changed_files": changed_files,
                "output": output,
                "success": True,
            })

            self.logger.info(f"Step {self.step_count}: Patch applied successfully")
            return output, False, truncated

        except Exception as e:
            error_msg = f"Failed to apply patch: {e}"
            self.logger.error(error_msg)

            self.command_history.append({
                "step": self.step_count,
                "type": "patch",
                "error": str(e),
                "success": False,
            })

            return error_msg, False, True

    def step(self, cmd: str, timeout: int | None = None) -> tuple[str, bool, bool]:
        """
        Execute a command in the container.

        Args:
            cmd (str): Bash command to execute
            timeout (int | None): Command timeout in seconds (uses default if None)

        Returns:
            output (str): Command output (stdout + stderr)
            terminated (bool): Whether max steps reached or agent submitted
            truncated (bool): Whether timeout occurred

        Raises:
            RuntimeError: If environment not initialized (call reset() first)
        """
        if self.container is None:
            raise RuntimeError("Environment not initialized. Call reset() first.")

        if timeout is None:
            timeout = self.timeout_per_step

        self.step_count += 1
        self.logger.info(f"Step {self.step_count}: Executing command: {cmd}")

        # Check for submission command (agent is done)
        terminated = False
        if cmd.strip().lower() in ["submit", "exit", "done"]:
            terminated = True
            output = "Submission received. Computing reward..."
            self.logger.info("Agent submitted solution")
            self.command_history.append({
                "step": self.step_count,
                "command": cmd,
                "output": output,
                "exit_code": 0,
                "timed_out": False,
                "terminated": True,
            })
            return output, terminated, False

        # Execute command with timeout
        try:
            result_output, timed_out, runtime = exec_run_with_timeout(
                self.container,
                f'bash -c "{cmd}"',
                timeout=timeout,
            )

            truncated = timed_out

            # Log command execution
            self.command_history.append({
                "step": self.step_count,
                "command": cmd,
                "output": result_output,
                "timed_out": timed_out,
                "runtime": runtime,
                "terminated": False,
            })

            if timed_out:
                self.logger.warning(f"Step {self.step_count}: Command timed out after {timeout}s")
            else:
                self.logger.info(f"Step {self.step_count}: Command completed in {runtime:.2f}s")

            # Check if max steps reached
            if self.step_count >= self.max_steps:
                terminated = True
                self.logger.info(f"Max steps ({self.max_steps}) reached")

            return result_output, terminated, truncated

        except Exception as e:
            error_msg = f"Error executing command: {e}\n{traceback.format_exc()}"
            self.logger.error(error_msg)
            self.command_history.append({
                "step": self.step_count,
                "command": cmd,
                "error": str(e),
                "terminated": False,
            })
            return error_msg, False, False

    def compute_reward(self) -> dict[str, Any]:
        """
        Compute reward based on test results.

        This method:
        1. Runs the test suite in the container
        2. Parses test results
        3. Compares against gold results (F2P and P2P tests)
        4. Calculates reward based on resolution status

        Returns:
            dict containing:
                - reward (float): 1.0 if fully resolved, 0.0 otherwise
                - resolved (bool): Whether all F2P tests pass and no P2P regressions
                - tests_status (dict): Detailed test results
                - f2p_success (list): F2P tests that passed
                - f2p_failure (list): F2P tests that failed
                - p2p_success (list): P2P tests that passed
                - p2p_failure (list): P2P tests that failed (regressions)
                - resolution_rate (float): Percentage of F2P tests resolved

        Raises:
            RuntimeError: If environment not initialized
        """
        if self.container is None:
            raise RuntimeError("Environment not initialized. Call reset() first.")

        instance_id = self.instance[KEY_INSTANCE_ID]
        log_path = self.log_dir / self.run_id / instance_id
        self.logger.info("Computing reward by running tests...")

        try:
            # Get repository profile
            rp = registry.get_from_inst(self.instance)

            # Get test command
            test_command, _ = rp.get_test_cmd(self.instance, f2p_only=self.f2p_only)

            # Create and run test script
            from swesmith.constants import TEST_OUTPUT_START, TEST_OUTPUT_END

            eval_script = "\n".join([
                "#!/bin/bash",
                "set -uxo pipefail",
                f"cd {DOCKER_WORKDIR}",
                f": '{TEST_OUTPUT_START}'",
                test_command,
                f": '{TEST_OUTPUT_END}'",
            ]) + "\n"

            # Save test script to log directory
            test_script_path = log_path / "test_eval.sh"
            test_script_path.write_text(eval_script)
            self.logger.info(f"Test script saved to {test_script_path}")

            # Copy script to container and execute
            from swebench.harness.docker_utils import copy_to_container
            copy_to_container(self.container, test_script_path, Path("/eval.sh"))

            # Execute test script in container
            test_output, timed_out, runtime = exec_run_with_timeout(
                self.container,
                "/bin/bash /eval.sh",
                timeout=rp.timeout,
            )

            # Save test output
            test_output_path = log_path / "test_output.txt"
            test_output_path.write_text(test_output)
            self.logger.info(f"Test output saved to {test_output_path}")
            self.logger.info(f"Test runtime: {runtime:.2f}s")

            if timed_out:
                self.logger.warning(f"Tests timed out after {rp.timeout}s")

            # Parse test results and compute reward
            from swebench.harness.constants import FAIL_TO_PASS, PASS_TO_PASS

            # Create a dummy prediction dict for get_eval_report
            prediction = {
                "instance_id": instance_id,
                "model_patch": "interactive",  # Placeholder since we're not using a patch
                "model_name_or_path": "interactive_agent",
            }

            # Use existing evaluation logic
            report = get_eval_report(
                prediction,
                self.instance,
                str(test_output_path),
                self.f2p_only
            )

            # Extract detailed metrics
            reward = 1.0 if report.get("resolved", False) else 0.0
            tests_status = report.get("tests_status", {})

            f2p_success = tests_status.get(FAIL_TO_PASS, {}).get("success", [])
            f2p_failure = tests_status.get(FAIL_TO_PASS, {}).get("failure", [])
            p2p_success = tests_status.get(PASS_TO_PASS, {}).get("success", [])
            p2p_failure = tests_status.get(PASS_TO_PASS, {}).get("failure", [])

            total_f2p = len(f2p_success) + len(f2p_failure)
            resolution_rate = len(f2p_success) / total_f2p if total_f2p > 0 else 0.0

            result = {
                "reward": reward,
                "resolved": report.get("resolved", False),
                "patch_exists": report.get("patch_exists", True),
                "tests_status": tests_status,
                "f2p_success": f2p_success,
                "f2p_failure": f2p_failure,
                "p2p_success": p2p_success,
                "p2p_failure": p2p_failure,
                "resolution_rate": resolution_rate,
                "total_f2p": total_f2p,
                "total_p2p": len(p2p_success) + len(p2p_failure),
                "timed_out": timed_out,
                "test_runtime": runtime,
            }

            # Save reward report
            report_path = log_path / "reward_report.json"
            with open(report_path, "w") as f:
                json.dump(result, f, indent=2)

            self.logger.info(f"Reward: {reward:.2f}")
            self.logger.info(f"Resolved: {result['resolved']}")
            self.logger.info(f"F2P Success: {len(f2p_success)}/{total_f2p}")
            self.logger.info(f"P2P Regressions: {len(p2p_failure)}")

            return result["reward"]

        except Exception as e:
            error_msg = f"Error computing reward: {e}\n{traceback.format_exc()}"
            self.logger.error(error_msg)
            result = {
                "reward": 0.0,
                "resolved": False,
                "error": str(e),
                "traceback": traceback.format_exc(),
            }
            
            return result["reward"]

    def close(self):
        """Clean up environment resources."""
        if self.container is not None:
            try:
                instance_id = self.instance[KEY_INSTANCE_ID]
                self.logger.info(f"Cleaning up container for {instance_id}")

                # Save command history
                log_path = self.log_dir / self.run_id / instance_id
                history_path = log_path / "command_history.json"
                with open(history_path, "w") as f:
                    json.dump({
                        "total_steps": self.step_count,
                        "commands": self.command_history,
                    }, f, indent=2)

                # Cleanup container
                cleanup_container(self.client, self.container, self.logger)
                self.container = None
                self.client = None
                self.logger.info("Environment closed successfully")

            except Exception as e:
                if self.logger:
                    self.logger.error(f"Error closing environment: {e}")
                print(f"Error closing environment: {e}")

    def _get_initial_observation(self) -> str:
        """
        Construct initial observation for the agent.

        Returns:
            str: Formatted observation containing task information
        """
        instance_id = self.instance[KEY_INSTANCE_ID]
        problem_statement = self.instance.get("problem_statement", "No problem statement provided.")
        hints = self.instance.get("hints", "")

        observation = f"""# SWE-smith Task Environment

**Instance ID:** {instance_id}
**Repository:** {self.instance.get('repo', 'Unknown')}

## Problem Statement
{problem_statement}

## Hints
{hints if hints else "No hints provided."}

## Available Commands
- Use bash commands to explore the repository
- Modify files to fix the bug
- Run tests to check your solution
- Type 'submit' when you're done to compute the final reward

## Working Directory
{DOCKER_WORKDIR}

## Instructions
1. Explore the codebase to understand the bug
2. Make necessary changes to fix the issue
3. Test your changes
4. Submit when ready

You have {self.max_steps} steps to solve this task.
"""
        return observation

    def get_state(self) -> dict:
        """
        Get current environment state.

        Returns:
            dict: Current state information
        """
        return {
            "step_count": self.step_count,
            "max_steps": self.max_steps,
            "instance_id": self.instance[KEY_INSTANCE_ID],
            "command_history_length": len(self.command_history),
            "container_running": self.container is not None,
        }

    def __enter__(self):
        """Context manager entry."""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit."""
        self.close()


# Convenience function for creating environments
def make_environment(
    instance: dict,
    run_id: str,
    log_dir: Path,
    max_steps: int = 100,
    timeout_per_step: int = 30,
    f2p_only: bool = False,
) -> SWESmithEnvironment:
    """
    Factory function to create a SWESmithEnvironment.

    Args:
        instance: Task instance dictionary
        run_id: Unique identifier for this run
        log_dir: Directory for logging
        max_steps: Maximum number of steps allowed
        timeout_per_step: Timeout per command in seconds
        f2p_only: Whether to only run F2P tests

    Returns:
        SWESmithEnvironment: Configured environment instance
    """
    return SWESmithEnvironment(
        instance=instance,
        run_id=run_id,
        log_dir=log_dir,
        max_steps=max_steps,
        timeout_per_step=timeout_per_step,
        f2p_only=f2p_only,
    )
