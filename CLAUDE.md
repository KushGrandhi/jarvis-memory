# Jarvis — working rules

## Discriminator review (mandatory)
Before building any technical thing here (architecture, integration, schema, code), spawn an independent reviewer agent (not the author) that:
1. States the goal as a testable acceptance criterion.
2. Loads the best-matching skill/expertise for the domain.
3. Compares the real alternatives against that criterion using evidence (docs, prototype, test run). Opinion doesn't count.
4. Returns approve/reject with reasons. Only approved options get built.

If fit can't be shown yet, prototype first and say so. Schemas start from the data model (entities, lifecycle, access patterns), stay minimal, and every field has a concrete use.
