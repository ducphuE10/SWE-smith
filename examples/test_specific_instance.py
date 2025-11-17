"""
Test SWESmithEnvironment with specific instance.
"""

from pathlib import Path
from datasets import load_dataset
from swesmith.harness.environment import SWESmithEnvironment


def test_specific_instance():
    """Test with python-trio__trio.cfbbe2c1.func_pm_ctrl_shuffle__gvj3feji"""

    print("="*80)
    print("Testing SWESmithEnvironment with specific instance")
    print("="*80)

    # Load the specific instance
    print("\n1. Loading dataset and finding instance...")
    dataset = load_dataset('SWE-bench/SWE-smith', split='train')

    instance = None
    for inst in dataset:
        if inst['instance_id'] == 'python-trio__trio.cfbbe2c1.func_pm_ctrl_shuffle__gvj3feji':
            instance = inst
            break

    if instance is None:
        print("ERROR: Instance not found!")
        return False

    print(f"✓ Found instance: {instance['instance_id']}")
    print(f"  Repo: {instance['repo']}")
    print(f"  Problem: {instance['problem_statement'][:200]}...")

    # Create environment
    print("\n2. Creating environment...")
    import time
    run_id = f"test_trio_{int(time.time())}"
    env = SWESmithEnvironment(
        instance=instance,
        run_id=run_id,
        log_dir=Path("logs/test_specific"),
        max_steps=20,
        timeout_per_step=60,
    )
    print("✓ Environment created")

    try:
        # Reset environment
        print("\n3. Resetting environment (pulling image and setting up container)...")
        print("   This may take a few minutes on first run...")
        observation, info = env.reset()
        print("✓ Environment reset successfully")
        print(f"\n{'-'*80}")
        print("INITIAL OBSERVATION:")
        print(f"{'-'*80}")
        print(observation)
        print(f"{'-'*80}\n")

        # Test basic commands
        print("4. Testing basic commands...")

        commands = [
            ("pwd", "Check working directory"),
            ("ls -la", "List files"),
            ("git status", "Check git status"),
            ("git log --oneline -3", "Show recent commits"),
            ("find . -name '*.py' -type f | head -10", "Find Python files"),
        ]

        for cmd, description in commands:
            print(f"\n   {description}:")
            print(f"   >>> {cmd}")
            output, terminated, truncated = env.step(cmd, timeout=30)

            if truncated:
                print("   ⚠️  Command timed out!")
            elif terminated:
                print("   ⚠️  Environment terminated")
                break
            else:
                # Show output (limit to 500 chars)
                output_preview = output[:500] + "..." if len(output) > 500 else output
                print(f"   Output:\n{output_preview}\n")

        # Get environment state
        print("\n5. Checking environment state...")
        state = env.get_state()
        print(f"   Steps taken: {state['step_count']}/{state['max_steps']}")
        print(f"   Container running: {state['container_running']}")

        # Test compute_reward (baseline - no changes)
        print("\n6. Computing baseline reward (no changes made)...")
        print("   Running tests (this may take a minute)...")
        reward_info = env.compute_reward()

        print(f"\n   {'='*60}")
        print(f"   REWARD RESULTS:")
        print(f"   {'='*60}")
        print(f"   Reward: {reward_info['reward']}")
        print(f"   Resolved: {reward_info['resolved']}")
        print(f"   Test Runtime: {reward_info.get('test_runtime', 0):.2f}s")
        print(f"   Timed Out: {reward_info.get('timed_out', False)}")

        # F2P tests
        f2p_success = reward_info.get('f2p_success', [])
        f2p_failure = reward_info.get('f2p_failure', [])
        total_f2p = reward_info.get('total_f2p', 0)
        print(f"\n   F2P Tests (Fail-to-Pass):")
        print(f"   - Passed: {len(f2p_success)}/{total_f2p}")
        print(f"   - Failed: {len(f2p_failure)}/{total_f2p}")

        if f2p_failure:
            print(f"\n   Failing F2P tests (first 5):")
            for test in f2p_failure[:5]:
                print(f"     - {test}")

        # P2P tests
        p2p_success = reward_info.get('p2p_success', [])
        p2p_failure = reward_info.get('p2p_failure', [])
        total_p2p = reward_info.get('total_p2p', 0)
        print(f"\n   P2P Tests (Pass-to-Pass):")
        print(f"   - Maintained: {len(p2p_success)}/{total_p2p}")
        print(f"   - Regressed: {len(p2p_failure)}/{total_p2p}")

        if p2p_failure:
            print(f"\n   P2P regressions (first 5):")
            for test in p2p_failure[:5]:
                print(f"     - {test}")

        print(f"\n   Resolution Rate: {reward_info.get('resolution_rate', 0):.2%}")

        # Check logs
        print("\n7. Checking generated logs...")
        log_path = Path("logs/test_specific/test_trio") / instance['instance_id']

        log_files = [
            "run_instance.log",
            "command_history.json",
            "test_output.txt",
            "test_eval.sh",
            "reward_report.json",
        ]

        for log_file in log_files:
            file_path = log_path / log_file
            if file_path.exists():
                size = file_path.stat().st_size
                print(f"   ✓ {log_file} ({size} bytes)")
            else:
                print(f"   ✗ {log_file} (missing)")

        print("\n8. Test completed successfully! ✓")
        print("\n" + "="*80)
        print("SUMMARY")
        print("="*80)
        print(f"Instance: {instance['instance_id']}")
        print(f"Commands executed: {state['step_count']}")
        print(f"Baseline reward: {reward_info['reward']}")
        print(f"F2P tests passed: {len(f2p_success)}/{total_f2p}")
        print(f"P2P tests maintained: {len(p2p_success)}/{total_p2p}")
        print(f"Logs saved to: {log_path}")
        print("="*80)

        return True

    except Exception as e:
        print(f"\n❌ Error during test: {e}")
        import traceback
        traceback.print_exc()
        return False

    finally:
        # Clean up
        print("\n9. Cleaning up environment...")
        env.close()
        print("   ✓ Environment closed")


if __name__ == "__main__":
    import sys

    success = test_specific_instance()

    if success:
        print("\n✓ TEST PASSED")
        sys.exit(0)
    else:
        print("\n✗ TEST FAILED")
        sys.exit(1)
