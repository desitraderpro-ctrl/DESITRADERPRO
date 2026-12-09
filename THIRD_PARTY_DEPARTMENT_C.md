# Department C model dependencies

Department C uses the existing NumPy runtime for deterministic calculations and its Logistic Regression baseline. The packaged optional training path includes LightGBM 4.6.0 (MIT) and SciPy 1.16.3 (BSD-3-Clause and bundled component notices). Distribution license files are retained with the Python package metadata.

No trained movement model is shipped. Model training requires actual forward MT5 observations collected by Department C, sufficient class coverage, purged chronological validation, calibration, and held-out test acceptance. Training and model evaluation do not submit broker orders.
