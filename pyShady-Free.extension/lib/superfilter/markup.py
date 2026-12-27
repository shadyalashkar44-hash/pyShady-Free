# -*- coding: utf-8 -*-
"""Shared transaction helper."""

from Autodesk.Revit.DB import FailureProcessingResult, FailureSeverity, IFailuresPreprocessor


class QuietWarnings(IFailuresPreprocessor):
    """Drop Revit warnings (not errors) so a transaction commits without dialogs."""
    def PreprocessFailures(self, accessor):
        for f in accessor.GetFailureMessages():
            if f.GetSeverity() == FailureSeverity.Warning:
                accessor.DeleteWarning(f)
        return FailureProcessingResult.Continue
