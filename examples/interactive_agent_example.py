"""
Example of using the SWESmithEnvironment for interactive agent development.

This script demonstrates:
1. Loading a task instance
2. Initializing the environment
3. Executing commands interactively
4. Computing rewards based on test results
"""

import json
from pathlib import Path
from datasets import load_dataset

from swesmith.harness.environment import SWESmithEnvironment


def simple_agent_example():
    """Example of a simple scripted agent using the environment."""

    # Load a task instance from the dataset
    dataset = load_dataset("SWE-bench/SWE-smith", split="test")
    instance = dataset[0]  # Use first instance

    print(f"Loading instance: {instance['instance_id']}")

    # Create environment
    env = SWESmithEnvironment(
        instance=instance,
        run_id="example_run_001",
        log_dir=Path("logs/interactive"),
        max_steps=50,
        timeout_per_step=30,
        f2p_only=False,
    )

    try:
        # Reset environment
        observation, info = env.reset()
        print("\n" + "="*80)
        print("INITIAL OBSERVATION")
        print("="*80)
        print(observation)
        print("\n" + "="*80)
        print("TASK INFO")
        print("="*80)
        print(json.dumps(info, indent=2))

        # Example interaction sequence
        commands = [
            "pwd",
            "ls -la",
            "git status",
            "find . -name '*.py' -type f | head -20",
            "git log --oneline -5",
        ]

        for cmd in commands:
            print(f"\n>>> Executing: {cmd}")
            output, terminated, truncated = env.step(cmd)
            print(f"Output:\n{output}")

            if terminated:
                print("Environment terminated")
                break
            if truncated:
                print("Command timed out!")

        # Compute reward
        print("\n" + "="*80)
        print("COMPUTING REWARD")
        print("="*80)

        reward_info = env.compute_reward()
        print(f"\nReward: {reward_info['reward']}")
        print(f"Resolved: {reward_info['resolved']}")
        print(f"F2P Success: {len(reward_info['f2p_success'])}/{reward_info['total_f2p']}")
        print(f"P2P Regressions: {len(reward_info['p2p_failure'])}/{reward_info['total_p2p']}")
        print(f"Resolution Rate: {reward_info['resolution_rate']:.2%}")

        # Show detailed results
        if reward_info['f2p_failure']:
            print(f"\nFailing F2P tests:")
            for test in reward_info['f2p_failure']:
                print(f"  - {test}")

        if reward_info['p2p_failure']:
            print(f"\nRegression (P2P failures):")
            for test in reward_info['p2p_failure']:
                print(f"  - {test}")

    finally:
        # Clean up
        env.close()


def interactive_agent_example():
    """Example of an agent that interacts with user input."""

    # Load dataset
    dataset = load_dataset("SWE-bench/SWE-smith", split="test")

    # Let user choose instance
    print("Available instances:")
    for i, inst in enumerate(dataset[:5]):
        print(f"{i}: {inst['instance_id']}")

    idx = int(input("\nSelect instance index (0-4): "))
    instance = dataset[idx]

    # Create environment
    env = SWESmithEnvironment(
        instance=instance,
        run_id="interactive_run",
        log_dir=Path("logs/interactive"),
        max_steps=100,
        timeout_per_step=60,
    )

    try:
        # Reset
        observation, info = env.reset()
        print("\n" + observation)

        # Interactive loop
        while True:
            cmd = input("\n>>> Enter command (or 'submit' to finish): ").strip()

            if not cmd:
                continue

            # Execute command
            output, terminated, truncated = env.step(cmd, timeout=60)
            print(output)

            if truncated:
                print("\n⚠️  Command timed out!")

            # Check state
            state = env.get_state()
            print(f"\n[Step {state['step_count']}/{state['max_steps']}]")

            if terminated:
                print("\n✓ Agent submitted or max steps reached")
                break

        # Compute final reward
        print("\n" + "="*80)
        print("COMPUTING FINAL REWARD...")
        print("="*80)

        reward_info = env.compute_reward()

        print(f"\n{'🎉 SUCCESS!' if reward_info['resolved'] else '❌ NOT RESOLVED'}")
        print(f"\nReward: {reward_info['reward']}")
        print(f"F2P Tests Passed: {len(reward_info['f2p_success'])}/{reward_info['total_f2p']}")
        print(f"P2P Tests Maintained: {len(reward_info['p2p_success'])}/{reward_info['total_p2p']}")
        print(f"Resolution Rate: {reward_info['resolution_rate']:.2%}")

        # Show command history
        print(f"\nTotal commands executed: {state['step_count']}")

    finally:
        env.close()


def reinforcement_learning_agent_example():
    """Example skeleton for a reinforcement learning agent."""

    # Load dataset
    dataset = load_dataset("SWE-bench/SWE-smith", split="test")
    instance = dataset[0]

    # Create environment
    env = SWESmithEnvironment(
        instance=instance,
        run_id="rl_agent_run",
        log_dir=Path("logs/rl_agent"),
        max_steps=100,
    )

    try:
        # Reset environment
        observation, info = env.reset()

        # Your RL agent loop
        done = False
        total_reward = 0

        while not done:
            # Agent selects action (command) based on observation
            # This is where you'd plug in your policy network
            action = agent_select_action(observation)

            # Execute action
            observation, terminated, truncated = env.step(action)

            # Check if episode is done
            done = terminated or truncated

            # You can compute intermediate rewards here if needed
            # (e.g., based on test results after each file modification)

        # Compute final reward
        reward_info = env.compute_reward()
        total_reward = reward_info['reward']

        print(f"Episode finished with reward: {total_reward}")
        print(f"Resolved: {reward_info['resolved']}")

        # Your RL agent would use this reward to update policy
        # agent.update(total_reward)

    finally:
        env.close()


def agent_select_action(observation: str) -> str:
    """
    Placeholder for agent action selection.

    In a real RL agent, this would:
    - Parse the observation
    - Use a policy network to select the next command
    - Return the command string
    """
    # Placeholder: return a simple command
    return "ls"


def batch_evaluation_example():
    """Example of evaluating an agent on multiple instances."""

    # Load dataset
    dataset = load_dataset("SWE-bench/SWE-smith", split="test")

    # Select instances to evaluate
    instances = dataset[:5]  # First 5 instances

    results = []

    for i, instance in enumerate(instances):
        print(f"\n{'='*80}")
        print(f"Evaluating instance {i+1}/{len(instances)}: {instance['instance_id']}")
        print(f"{'='*80}\n")

        # Create environment
        env = SWESmithEnvironment(
            instance=instance,
            run_id=f"batch_eval_{i}",
            log_dir=Path("logs/batch_eval"),
            max_steps=50,
        )

        try:
            # Reset
            observation, info = env.reset()

            # Run your agent
            # (This is a placeholder - replace with your agent logic)
            commands = [
                "ls",
                "git status",
                "submit",  # Agent submits
            ]

            for cmd in commands:
                output, terminated, truncated = env.step(cmd)
                if terminated:
                    break

            # Compute reward
            reward_info = env.compute_reward()

            # Store results
            results.append({
                "instance_id": instance['instance_id'],
                "reward": reward_info['reward'],
                "resolved": reward_info['resolved'],
                "resolution_rate": reward_info['resolution_rate'],
                "f2p_success": len(reward_info['f2p_success']),
                "f2p_total": reward_info['total_f2p'],
            })

            print(f"Result: {'✓ RESOLVED' if reward_info['resolved'] else '✗ NOT RESOLVED'}")

        finally:
            env.close()

    # Print summary
    print("\n" + "="*80)
    print("EVALUATION SUMMARY")
    print("="*80)

    total_resolved = sum(1 for r in results if r['resolved'])
    avg_resolution_rate = sum(r['resolution_rate'] for r in results) / len(results)

    print(f"\nTotal Instances: {len(results)}")
    print(f"Resolved: {total_resolved} ({total_resolved/len(results):.2%})")
    print(f"Average Resolution Rate: {avg_resolution_rate:.2%}")

    print("\nPer-instance results:")
    for r in results:
        status = "✓" if r['resolved'] else "✗"
        print(f"  {status} {r['instance_id']}: {r['f2p_success']}/{r['f2p_total']} F2P tests passed")


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1:
        mode = sys.argv[1]
    else:
        print("Usage: python interactive_agent_example.py [simple|interactive|rl|batch]")
        print("\nRunning simple example by default...\n")
        mode = "simple"

    if mode == "simple":
        simple_agent_example()
    elif mode == "interactive":
        interactive_agent_example()
    elif mode == "rl":
        reinforcement_learning_agent_example()
    elif mode == "batch":
        batch_evaluation_example()
    else:
        print(f"Unknown mode: {mode}")
        print("Available modes: simple, interactive, rl, batch")
