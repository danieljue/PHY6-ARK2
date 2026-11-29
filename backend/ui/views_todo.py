"""Routes that exist, nav links that work, and no page behind them yet.

The shell declares the full navigation before the screens are built, so that each work
package owns its own module and nobody has to edit `base.html`, `ui/urls.py` or
`ui/src/policy.py` to land a page. A nav link that 500s would be worse than a nav link that
says what is missing, so these placeholders render a sentence.

The three classes exist because the policy audit is exact: a placeholder must answer exactly
the verbs its route was declared to answer, no more. `TemplateView` inherits Django's full
verb list, and a placeholder that offers DELETE is a policy violation, correctly.

Replace the placeholder in your own `urls_*.py` with the real view. Keep the route name --
the nav, and `test_policy.py`'s closed set, are pinned to it.
"""

from django.views.generic import TemplateView


class TodoView(TemplateView):
    """A read-only screen that is not built yet."""

    template_name = "ui/todo.html"
    #: Set per route via `as_view(section=...)`; a class attribute because `as_view` only
    #: accepts keywords that already exist on the class.
    section = "This screen"
    http_method_names = ["get", "head", "options"]


class TodoWritableView(TodoView):
    """A settings-style screen: readable, and writable once it is implemented."""

    http_method_names = ["get", "head", "options", "post"]

    def post(self, request, *args, **kwargs):
        return self.render_to_response(self.get_context_data())


class TodoActionView(TodoView):
    """An action with no page of its own: POST only, and honest about it."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        return self.render_to_response(self.get_context_data())
