"""Re-run only the isolated store tests. No browser, account or real database access."""
import unittest
from tests.test_core import StoreTests
def repeat(name, n):
    result=unittest.TestResult()
    for _ in range(n):
        StoreTests(name).run(result)
        if not result.wasSuccessful() or result.skipped:
            raise RuntimeError((result.errors,result.failures,result.skipped))
    print(name, result.testsRun, 'passed')
if __name__=='__main__':
    repeat('test_concurrent_claim_only_once',100)
    repeat('test_crash_becomes_uncertain_and_manual_resolution',10)
    repeat('test_late_receipt_does_not_overwrite_human_handoff',10)
