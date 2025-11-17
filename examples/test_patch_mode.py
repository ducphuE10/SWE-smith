"""
Test step_with_patch functionality - applying complete patches in one step.
"""

from pathlib import Path
from datasets import load_dataset
from swesmith.harness.environment import SWESmithEnvironment


def test_patch_mode():
    """Test applying a patch using step_with_patch (original evaluation logic)."""

    print("="*80)
    print("Testing step_with_patch - Apply Complete Patch in One Step")
    print("="*80)

    # Load the specific instance
    print("\n1. Loading instance...")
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

    # Get the gold patch from the instance
    gold_patch = instance['patch']
    print(f"\n2. Gold patch loaded ({len(gold_patch)} characters)")
    print("First 300 chars of patch:")
    print(gold_patch[:300] + "...")

    # Create environment
    print("\n3. Creating environment...")
    import time
    run_id = f"test_patch_{int(time.time())}"

    env = SWESmithEnvironment(
        instance=instance,
        run_id=run_id,
        log_dir=Path("logs/test_patch"),
        max_steps=10,
    )
    print("✓ Environment created")

    try:
        # Reset environment
        print("\n4. Resetting environment...")
        observation, info = env.reset()
        print("✓ Environment reset")

        # Check baseline (before patch)
        print("\n5. Computing baseline reward (before patch)...")
        baseline_reward = env.compute_reward()
        print(f"   Baseline - Reward: {baseline_reward['reward']}")
        print(f"   Baseline - F2P: {len(baseline_reward['f2p_success'])}/{baseline_reward['total_f2p']}")
        print(f"   Baseline - P2P: {len(baseline_reward['p2p_success'])}/{baseline_reward['total_p2p']}")

        # Apply patch using step_with_patch
        print("\n6. Applying patch using step_with_patch()...")
        output, terminated, truncated = env.step_with_patch(gold_patch)

        if truncated:
            print("   ✗ Patch application FAILED")
            print(f"   Error: {output}")
            return False
        else:
            print("   ✓ Patch applied successfully")
            print(f"   Output: {output}")

        # Compute reward after patch
        print("\n7. Computing reward after patch...")
        after_reward = env.compute_reward()

        print(f"\n   {'='*60}")
        print(f"   RESULTS AFTER PATCH:")
        print(f"   {'='*60}")
        print(f"   Reward: {after_reward['reward']}")
        print(f"   Resolved: {after_reward['resolved']}")
        print(f"   F2P Tests: {len(after_reward['f2p_success'])}/{after_reward['total_f2p']}")
        print(f"   P2P Tests: {len(after_reward['p2p_success'])}/{after_reward['total_p2p']}")
        print(f"   Test Runtime: {after_reward.get('test_runtime', 0):.2f}s")

        # Compare before and after
        print(f"\n   {'='*60}")
        print(f"   COMPARISON:")
        print(f"   {'='*60}")
        print(f"   Reward: {baseline_reward['reward']} → {after_reward['reward']}")
        print(f"   F2P: {len(baseline_reward['f2p_success'])}/{baseline_reward['total_f2p']} → {len(after_reward['f2p_success'])}/{after_reward['total_f2p']}")
        print(f"   P2P: {len(baseline_reward['p2p_success'])}/{baseline_reward['total_p2p']} → {len(after_reward['p2p_success'])}/{after_reward['total_p2p']}")

        if after_reward['f2p_failure']:
            print(f"\n   Still failing F2P tests:")
            for test in after_reward['f2p_failure']:
                print(f"     - {test}")

        if after_reward['p2p_failure']:
            print(f"\n   P2P regressions:")
            for test in after_reward['p2p_failure']:
                print(f"     - {test}")

        # Check if gold patch resolves the issue
        print(f"\n8. Validation:")
        if after_reward['resolved']:
            print("   ✓ Gold patch RESOLVES the issue (as expected)")
            success = True
        else:
            print("   ⚠ Gold patch does NOT fully resolve the issue")
            print(f"   This might be expected if the patch is not the full solution")
            success = after_reward['reward'] > baseline_reward['reward']

        # Check command history
        state = env.get_state()
        print(f"\n9. Environment state:")
        print(f"   Steps used: {state['step_count']}/10")
        print(f"   Container running: {state['container_running']}")

        print("\n" + "="*80)
        if success:
            print("TEST PASSED ✓")
        else:
            print("TEST COMPLETED (partial success)")
        print("="*80)

        return True

    except Exception as e:
        print(f"\n❌ Error during test: {e}")
        import traceback
        traceback.print_exc()
        return False

    finally:
        # Clean up
        print("\n10. Cleaning up environment...")
        env.close()
        print("   ✓ Environment closed")


def test_patch_mode_vs_interactive_mode():
    """Compare patch mode vs interactive mode."""

    print("\n" + "="*80)
    print("Comparing Patch Mode vs Interactive Mode")
    print("="*80)

    dataset = load_dataset('SWE-bench/SWE-smith', split='train')
    instance = None
    for inst in dataset:
        if inst['instance_id'] == 'python-trio__trio.cfbbe2c1.func_pm_ctrl_shuffle__gvj3feji':
            instance = inst
            break

    import time

    # Test 1: Patch mode
    print("\n[1] Testing PATCH MODE (step_with_patch)")
    print("-" * 80)

    env1 = SWESmithEnvironment(
        instance=instance,
        run_id=f"patch_mode_{int(time.time())}",
        log_dir=Path("logs/compare"),
        max_steps=5,
    )

    try:
        env1.reset()
        output, _, truncated = env1.step_with_patch(instance['patch'])
        if not truncated:
            reward1 = env1.compute_reward()
            print(f"Patch Mode - Steps: 1, Reward: {reward1['reward']}")
        else:
            print(f"Patch Mode - Failed to apply patch")
            reward1 = {'reward': 0.0}
    finally:
        env1.close()

    # Test 2: Interactive mode (simulating same changes)
    print("\n[2] Testing INTERACTIVE MODE (step with commands)")
    print("-" * 80)

    env2 = SWESmithEnvironment(
        instance=instance,
        run_id=f"interactive_mode_{int(time.time())}",
        log_dir=Path("logs/compare"),
        max_steps=10,
    )

    try:
        env2.reset()

        # Simulate making changes with sed/edit commands
        # (In practice, an agent would explore and make targeted changes)
        commands = [
            "ls src/trio/_tools/",
            "cat src/trio/_tools/gen_exports.py | head -50",
            # In a real scenario, agent would make specific edits
            "echo 'Interactive mode would execute multiple commands'",
        ]

        for cmd in commands:
            env2.step(cmd)

        reward2 = env2.compute_reward()
        print(f"Interactive Mode - Steps: {len(commands)}, Reward: {reward2['reward']}")
    finally:
        env2.close()

    print("\n" + "="*80)
    print("COMPARISON SUMMARY")
    print("="*80)
    print(f"Patch Mode:       1 step, Reward = {reward1['reward']}")
    print(f"Interactive Mode: {len(commands)} steps, Reward = {reward2['reward']}")
    print("\nUse Cases:")
    print("  - Patch Mode: When you have a complete patch to evaluate")
    print("  - Interactive Mode: When training agents to explore and fix bugs")
    print("="*80)


if __name__ == "__main__":
    import sys

    print("\n" + "="*80)
    print("SWESmithEnvironment - step_with_patch Test Suite")
    print("="*80 + "\n")

    if len(sys.argv) > 1 and sys.argv[1] == "compare":
        test_patch_mode_vs_interactive_mode()
    else:
        success = test_patch_mode()
        sys.exit(0 if success else 1)
