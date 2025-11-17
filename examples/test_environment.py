"""
Simple test script to verify SWESmithEnvironment works correctly.

Usage:
    python test_environment.py
"""

from pathlib import Path
from datasets import load_dataset
from swesmith.harness.environment import SWESmithEnvironment


def test_environment_basic():
    """Test basic environment functionality."""
    print("="*80)
    print("Testing SWESmithEnvironment - Basic Functionality")
    print("="*80)

    # Load a task instance
    print("\n1. Loading dataset...")
    dataset = load_dataset("SWE-bench/SWE-smith", split="test")
    instance = dataset[0]
    print(f"   Loaded instance: {instance['instance_id']}")

    # Create environment
    print("\n2. Creating environment...")
    env = SWESmithEnvironment(
        instance=instance,
        run_id="test_basic",
        log_dir=Path("logs/test_env"),
        max_steps=10,
        timeout_per_step=30,
    )
    print("   ✓ Environment created")

    try:
        # Reset environment
        print("\n3. Resetting environment...")
        observation, info = env.reset()
        print("   ✓ Environment reset successfully")
        print(f"   Instance ID: {info['instance_id']}")
        print(f"   Repository: {info['repo']}")
        print(f"   Container: {info['container_name']}")

        # Test basic commands
        print("\n4. Testing basic commands...")

        commands = [
            ("pwd", "Check working directory"),
            ("ls -la", "List files"),
            ("git status", "Check git status"),
            ("echo 'Hello from environment'", "Echo test"),
        ]

        for cmd, description in commands:
            print(f"\n   {description}:")
            print(f"   >>> {cmd}")
            output, terminated, truncated = env.step(cmd, timeout=10)

            if truncated:
                print("   ⚠️  Command timed out!")
            elif terminated:
                print("   ⚠️  Environment terminated")
                break
            else:
                # Show first 200 chars of output
                output_preview = output[:200] + "..." if len(output) > 200 else output
                print(f"   {output_preview}")

        # Get environment state
        print("\n5. Checking environment state...")
        state = env.get_state()
        print(f"   Steps taken: {state['step_count']}/{state['max_steps']}")
        print(f"   Container running: {state['container_running']}")
        print(f"   Commands in history: {state['command_history_length']}")

        # Test compute_reward (without making changes - should fail)
        print("\n6. Testing reward computation (baseline - no changes)...")
        reward_info = env.compute_reward()
        print(f"   Reward: {reward_info['reward']}")
        print(f"   Resolved: {reward_info['resolved']}")
        print(f"   F2P tests: {len(reward_info.get('f2p_success', []))}/{reward_info.get('total_f2p', 0)}")
        print(f"   P2P tests: {len(reward_info.get('p2p_success', []))}/{reward_info.get('total_p2p', 0)}")

        if reward_info.get('f2p_failure'):
            print(f"   Failing F2P tests (first 3):")
            for test in reward_info['f2p_failure'][:3]:
                print(f"     - {test}")

        print("\n7. Test completed successfully! ✓")

    except Exception as e:
        print(f"\n❌ Error during test: {e}")
        import traceback
        traceback.print_exc()
        return False

    finally:
        # Clean up
        print("\n8. Cleaning up environment...")
        env.close()
        print("   ✓ Environment closed")

    print("\n" + "="*80)
    print("Test PASSED ✓")
    print("="*80)
    return True


def test_environment_with_submit():
    """Test environment with submit command."""
    print("\n" + "="*80)
    print("Testing SWESmithEnvironment - Submit Command")
    print("="*80)

    # Load dataset
    dataset = load_dataset("SWE-bench/SWE-smith", split="test")
    instance = dataset[0]

    env = SWESmithEnvironment(
        instance=instance,
        run_id="test_submit",
        log_dir=Path("logs/test_env"),
        max_steps=5,
    )

    try:
        observation, info = env.reset()
        print(f"Instance: {info['instance_id']}")

        # Execute some commands
        commands = ["pwd", "ls", "submit"]

        for cmd in commands:
            print(f"\n>>> {cmd}")
            output, terminated, truncated = env.step(cmd)
            print(f"Terminated: {terminated}")

            if terminated:
                print("✓ Submit command worked - environment terminated")
                break

        # Compute reward
        reward_info = env.compute_reward()
        print(f"\nFinal reward: {reward_info['reward']}")

        print("\nTest PASSED ✓")
        return True

    except Exception as e:
        print(f"\n❌ Error: {e}")
        import traceback
        traceback.print_exc()
        return False

    finally:
        env.close()


def test_environment_timeout():
    """Test command timeout functionality."""
    print("\n" + "="*80)
    print("Testing SWESmithEnvironment - Timeout Handling")
    print("="*80)

    dataset = load_dataset("SWE-bench/SWE-smith", split="test")
    instance = dataset[0]

    env = SWESmithEnvironment(
        instance=instance,
        run_id="test_timeout",
        log_dir=Path("logs/test_env"),
        max_steps=5,
        timeout_per_step=5,
    )

    try:
        observation, info = env.reset()
        print(f"Instance: {info['instance_id']}")

        # Test command with short timeout
        print("\n>>> sleep 10 (with 5s timeout)")
        output, terminated, truncated = env.step("sleep 10", timeout=5)

        if truncated:
            print("✓ Timeout handled correctly - command truncated")
            print("Test PASSED ✓")
            return True
        else:
            print("❌ Timeout not detected")
            return False

    except Exception as e:
        print(f"\n❌ Error: {e}")
        import traceback
        traceback.print_exc()
        return False

    finally:
        env.close()


if __name__ == "__main__":
    import sys

    print("\n" + "="*80)
    print("SWESmithEnvironment Test Suite")
    print("="*80 + "\n")

    tests = [
        ("Basic Functionality", test_environment_basic),
        ("Submit Command", test_environment_with_submit),
        ("Timeout Handling", test_environment_timeout),
    ]

    if len(sys.argv) > 1:
        test_name = sys.argv[1]
        test_map = {name.lower().replace(" ", "_"): func for name, func in tests}

        if test_name in test_map:
            success = test_map[test_name]()
            sys.exit(0 if success else 1)
        else:
            print(f"Unknown test: {test_name}")
            print(f"Available tests: {', '.join(test_map.keys())}")
            sys.exit(1)

    # Run all tests
    results = []
    for name, test_func in tests:
        try:
            print(f"\nRunning: {name}")
            success = test_func()
            results.append((name, success))
        except Exception as e:
            print(f"❌ Test '{name}' crashed: {e}")
            results.append((name, False))

    # Summary
    print("\n" + "="*80)
    print("Test Summary")
    print("="*80)

    for name, success in results:
        status = "✓ PASSED" if success else "✗ FAILED"
        print(f"{status}: {name}")

    total = len(results)
    passed = sum(1 for _, success in results if success)
    print(f"\nTotal: {passed}/{total} tests passed")

    sys.exit(0 if passed == total else 1)
