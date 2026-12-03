.. _analysis-guide:

Setting-up analyses
===================

Once we have a project and at least one event we can start to add analyses.
A single analysis with asimov is called a "production".

Asimov interacts with a number of different analysis pipelines in order to produce configuration files, generate DAGs (files used to launch the jobs on compute clusters), submit those jobs to clusters, and then handle any post-processing of the results.

In order to make starting an analysis as easy as possible asimov maps its standard configuration values to all of its supported pipelines.
This means that setting-up equivalent jobs with two different pipelines requires only a couple of commands.

Adding an analysis from a YAML file
-----------------------------------

One of the easiest ways to add an analysis to an event is to use a YAML file which describes its main settings.
Default settings can be added to a project on a pipeline-by-pipeline basis, so that they apply to all analyses using that pipeline.
For example, you might want to set some defaults which are applied to all ``bilby`` jobs which are run by asimov.

These pipeline defaults can be added by a ``configuration`` type YAML file.
For example, to set some sensible defaults for ``bilby`` we could make a file called ``bilby-defaults.yaml``, and then add this YAML data to the file:

.. code-block:: yaml

		kind: configuration
		pipelines:
  		  bilby:
		    sampler:
  		      sampler: dynesty
		    scheduler:
		      accounting group: ligo.dev.o4.cbc.pe.bilby
		      request cpus: 4

These settings will then be used by all of the bilby analyses in the project unless one of the settings is explicitly overwritten by the analysis settings.
We must apply these configurations to the project before they can be used.
This should be done with the ``asimov apply`` command.

.. code-block:: console

		$ asimov apply -f bilby-defaults.yaml

We can also add specific analyses to each event in the project using ``analysis`` type YAML files.
For example, to create a bilby analysis we would make a file called ``bilby-analysis.yaml``, and add this YAML data to the file:

.. code-block:: yaml

		kind: analysis
		name: Prod1
		pipeline: bilby
		approximant: IMRPhenomXPHM
		comment: Bilby parameter estimation job
		needs:
		  - Prod0

This will create an analysis called ``Prod1`` which uses bilby, and depends on another analysis called ``Prod1`` completing before it will be run.
Again we can add this analysis to the project with ``asimov apply`` by running

.. code-block:: console

		$ asimov apply -f bilby-analysis.yaml -e GW150914

Note how we had to specify ``-e GW150914`` so that asimov knew which event to add the analysis to (in this case, an event called ``GW150914``).
We could also add this information directly to the YAML file:

.. code-block:: yaml
		:emphasize-lines: 2

		kind: analysis
		event: GW150914
		name: Prod1
		pipeline: bilby
		approximant: IMRPhenomXPHM
		comment: Bilby parameter estimation job
		needs:
		  - Prod0

It's also possible to add multiple analyses to the same file, should you want to always add the same set of analyses to every event.
This is very useful if you want to add a set of analyses with a set of dependency relationships.
To take the above example, where there is a dependency on ``Prod0``, it might be helpful for your own organisation to keep its specification in the same file.
This can be done by separating the analysis descriptions with three hyphens (``---``).
For example:

.. code-block:: yaml

		kind: analysis
		name: Prod0
		pipeline: bayeswave
		comment: Bayeswave on-source PSD estimation job
		---
		kind: analysis
		name: Prod1
		pipeline: bilby
		approximant: IMRPhenomXPHM
		comment: Bilby parameter estimation job
		needs:
		  - Prod0

Now if we run ``asimov apply`` with this file both ``Prod0`` and ``Prod1`` will be added at the same time.

You can find curated analysis blueprint in the `curated settings repository <https://git.ligo.org/asimov/data/-/tree/main/analyses>`_.
Documentation for these blueprint files can be found in its repository: https://git.ligo.org/asimov/data/

For example, you can add the standard set of GWTC-3 analyses by running

.. code-block:: console

		$ asimov apply -f https://git.ligo.org/asimov/data/-/raw/main/analyses/production-default.yaml
		
Analysis dependencies
---------------------

An analysis can depend on other analyses, which are listed under ``needs``.
Asimov constructs a graph from the dependencies of all of the analyses, and runs them in the correct order.

Suppose you have an analysis called ``Prod0`` which produces PSDs which later analyses require.
A subsequent analysis can depend on it:

.. code-block:: yaml

   kind: analysis
   name: Prod1
   pipeline: bilby
   needs:
     - Prod0

``Prod1`` will not be set up and run until ``Prod0`` has been completed.
To depend on several analyses, list each of them.

Analysis status
---------------

Asimov uses its ledger to record the last known state of an analysis, in the form of a state machine.
Details of the possible states are documented in the :ref:`detailed analysis documentation<states>`.

By default a new analysis is given the ``ready`` state, meaning asimov will pick it up and start it as soon as its dependencies (if any) are met.

If you'd rather hold a job back until you're happy that all of its settings are correct, give it a different ``status`` in its blueprint, and set it to ``ready`` yourself once you want it to start:

.. code-block:: yaml

   kind: analysis
   name: Prod2
   pipeline: bilby
   status: wait

.. code-block:: console

   $ asimov production set GW150914 Prod2 --status ready

Pipeline template
-----------------

In order to start an analysis using one of the pipelines asimov must produce an appropriate configuration file for the pipeline generator.
These are generated using template files, which are specific to each pipeline.
When asimov builds pipelines it substitutes configuration values for each analysis into these templates.

A default template is included with asimov for each supported pipeline, however there may be situations where these are insufficient and another template is required.

A custom template can be chosen with the ``template`` setting:

.. code-block:: yaml

   kind: analysis
   name: Prod3
   pipeline: bilby
   template: testinggr.ini


You can find more information about configuration templates at the :ref:`templates` page of the documentation.
