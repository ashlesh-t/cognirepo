# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
#552 — ``get_service_endpoints`` returned ``count: 0`` for Spring (``@GetMapping``) and
ASP.NET Core minimal API (``app.MapGet``) services, which read as "no endpoints". Those
routes are now scanned, and languages without a scanner are listed in
``unsupported_languages``.
"""
from __future__ import annotations

import json

from intelligence.indexer import endpoint_scanner
from intelligence.indexer.endpoint_scanner import _scan_aspnet, _scan_jvm

SPRING_CONTROLLER = '''package com.example.petclinic;

import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/api/owners")
public class OwnerController {

    @GetMapping
    public List<Owner> listOwners() { return repo.findAll(); }

    @GetMapping("/{ownerId}")
    public Owner showOwner(@PathVariable int ownerId) { return repo.findById(ownerId); }

    @PostMapping(value = "/new", consumes = "application/json")
    public ResponseEntity<Owner> createOwner(@RequestBody Owner owner) { return save(owner); }

    @RequestMapping(path = {"/{ownerId}/edit", "/{ownerId}/update"},
                    method = {RequestMethod.PUT, RequestMethod.PATCH})
    @ResponseStatus(HttpStatus.OK)
    public void updateOwner(@PathVariable int ownerId) { }

    @RequestMapping("/legacy")
    public String legacy() { return "x"; }

    @DeleteMapping(path = "/{ownerId}")
    // removes the owner
    public void deleteOwner(@PathVariable int ownerId) { }
}
'''

KOTLIN_CONTROLLER = '''@RestController
class PetController {
    @GetMapping("/pets")
    fun listPets(): List<Pet> = repo.findAll()

    @PostMapping("/pets")
    suspend fun addPet(@RequestBody pet: Pet): Pet = repo.save(pet)
}
'''

MINIMAL_API = '''var builder = WebApplication.CreateBuilder(args);
var app = builder.Build();

app.MapGet("/items", () => db.Items.ToList());
app.MapGet("/items/{id}", async (int id, ItemDb db) => await db.Items.FindAsync(id));
app.MapPost("/items", ItemHandlers.Create);
app.MapDelete("/items/{id}", DeleteItem);
app.Map("/health", () => "ok");

var api = app.MapGroup("/api");
var todos = api.MapGroup("todos");
todos.MapPut("/{id}", TodoEndpoints.Update);
api.MapPatch("/settings", PatchSettings);

app.MapControllers();
app.Run();
'''


def _routes(endpoints):
    return [(e["method"], e["path_pattern"], e["function"]) for e in endpoints]


def test_spring_controller_with_class_prefix():
    eps = _scan_jvm(SPRING_CONTROLLER, "src/OwnerController.java")
    assert _routes(eps) == [
        ("GET", "/api/owners", "listOwners"),
        ("GET", "/api/owners/{ownerId}", "showOwner"),
        ("POST", "/api/owners/new", "createOwner"),
        ("PUT", "/api/owners/{ownerId}/edit", "updateOwner"),
        ("PATCH", "/api/owners/{ownerId}/edit", "updateOwner"),
        ("PUT", "/api/owners/{ownerId}/update", "updateOwner"),
        ("PATCH", "/api/owners/{ownerId}/update", "updateOwner"),
        ("ANY", "/api/owners/legacy", "legacy"),
        ("DELETE", "/api/owners/{ownerId}", "deleteOwner"),
    ]
    assert {e["framework"] for e in eps} == {"spring"}
    assert eps[0]["line"] == 9


def test_spring_kotlin_and_issue_example():
    assert _routes(_scan_jvm(KOTLIN_CONTROLLER, "PetController.kt")) == [
        ("GET", "/pets", "listPets"),
        ("POST", "/pets", "addPet"),
    ]
    issue = 'class OwnerController {\n  @GetMapping("/owners")\n  public List<Owner> owners() {}\n}\n'
    assert _routes(_scan_jvm(issue, "OwnerController.java")) == [("GET", "/owners", "owners")]


def test_spring_prefix_does_not_leak_into_the_next_class():
    src = (
        '@RequestMapping("/a")\nclass A {\n  @GetMapping("/x")\n  void x() {}\n}\n'
        'class B {\n  @GetMapping("/y")\n  void y() {}\n}\n'
    )
    assert _routes(_scan_jvm(src, "Controllers.java")) == [("GET", "/a/x", "x"), ("GET", "/y", "y")]


def test_aspnet_minimal_api_with_groups():
    eps = _scan_aspnet(MINIMAL_API, "Program.cs")
    assert _routes(eps) == [
        ("GET", "/items", "unknown"),
        ("GET", "/items/{id}", "unknown"),
        ("POST", "/items", "Create"),
        ("DELETE", "/items/{id}", "DeleteItem"),
        ("ANY", "/health", "unknown"),
        ("PUT", "/api/todos/{id}", "Update"),
        ("PATCH", "/api/settings", "PatchSettings"),
    ]
    assert {e["framework"] for e in eps} == {"aspnet"}


def _scan(tmp_path, monkeypatch, files):
    for name, body in files.items():
        f = tmp_path / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body, encoding="utf-8")
    out = tmp_path / ".cognirepo" / "index" / "endpoints.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("core.config.paths.endpoints_path", lambda: str(out))
    result = endpoint_scanner.scan_endpoints(str(tmp_path))
    return result, json.loads(out.read_text(encoding="utf-8"))


def test_scan_finds_controller_and_program_files(tmp_path, monkeypatch):
    result, saved = _scan(tmp_path, monkeypatch, {
        "src/main/java/OwnerController.java": SPRING_CONTROLLER,
        "Program.cs": MINIMAL_API,
    })
    assert result["count"] == 16
    assert saved["unsupported_languages"] == []
    assert {e["framework"] for e in saved["endpoints"]} == {"spring", "aspnet"}


def test_unsupported_languages_are_listed_instead_of_a_bare_zero(tmp_path, monkeypatch):
    result, saved = _scan(tmp_path, monkeypatch, {
        "app/controllers/users_controller.rb": "get '/users' => 'users#index'\n",
        "src/routes.php": "<?php Route::get('/users', [UserController::class, 'index']);\n",
        "README.md": "# docs\n",
    })
    assert result["count"] == 0
    assert saved["unsupported_languages"] == ["PHP", "Ruby"]


def test_mcp_tool_reports_unsupported_languages(tmp_path, monkeypatch):
    from interface.server import mcp_server

    registry = {"endpoints": [], "count": 0, "unsupported_languages": ["Ruby"]}
    monkeypatch.setattr(endpoint_scanner, "load_endpoint_registry", lambda _root=None: registry)
    monkeypatch.chdir(tmp_path)
    res = mcp_server.get_service_endpoints()
    assert res["count"] == 0
    assert res["unsupported_languages"] == ["Ruby"]

    registry = {"endpoints": [{"method": "GET"}], "count": 1, "unsupported_languages": []}
    res = mcp_server.get_service_endpoints()
    assert "unsupported_languages" not in res


SPRINGDOC_CONTROLLER = '''@RestController
@RequestMapping("/api/owners")
public class OwnerRestController {

    @Operation(summary = "Get owner (by id)", description = "Returns one owner")
    @ApiResponses(value = {
        @ApiResponse(responseCode = "200", description = "Found"),
        @ApiResponse(responseCode = "404", description = "Not found (no such id)")
    })
    @GetMapping("/{id}")
    public ResponseEntity<Owner> getOwner(@PathVariable int id) { return ok(id); }

    @GetMapping("/inline") public String inline() { return "x"; }

    @PostMapping
    @Operation(summary = "Create (owner)")
    public Owner create(@RequestBody Owner owner) { return owner; }
}
'''

KOTLIN_INLINE = '''@RestController
@RequestMapping("/v1")
class PetController(private val repo: PetRepo) {
    @GetMapping("/pets") fun listPets() = repo.findAll()
    @DeleteMapping("/pets/{id}") fun deletePet(@PathVariable id: Long) = repo.deleteById(id)
}
'''

JAXRS_RESOURCE = '''@Path("/owners")
@Produces(MediaType.APPLICATION_JSON)
public class OwnerResource {

    @GET
    public List<Owner> list() { return repo.listAll(); }

    @GET
    @Path("/{id}")
    public Owner get(@PathParam("id") long id) { return repo.findById(id); }

    @POST
    @Transactional
    public Response create(Owner owner) { return Response.ok().build(); }

    @Path("/{id}/pets")
    public PetResource pets() { return petResource; }
}
'''

ASPNET_CONTROLLER = '''using Microsoft.AspNetCore.Mvc;

namespace WebApi.Controllers;

[ApiController]
[Route("api/[controller]")]
public class WeatherForecastController : ControllerBase
{
    public WeatherForecastController(ILogger<WeatherForecastController> logger) { }

    [HttpGet(Name = "GetWeatherForecast")]
    public IEnumerable<WeatherForecast> Get() { return Forecasts(); }

    [HttpGet("{id:int}")]
    public ActionResult<WeatherForecast> GetById(int id) => Find(id);

    [HttpPost]
    [Route("bulk")]
    public async Task<IActionResult> CreateMany([FromBody] List<WeatherForecast> items) { return Ok(); }

    [HttpDelete("/admin/forecasts/{id}")]
    public IActionResult Delete(int id) { return NoContent(); }

    [HttpPut("{id}"), ProducesResponseType(204)]
    public IActionResult Update(int id, WeatherForecast item) { return NoContent(); }

    public int Count { get; set; }
}
'''


def test_spring_annotations_with_parens_and_multiline_blocks_keep_the_route():
    assert _routes(_scan_jvm(SPRINGDOC_CONTROLLER, "OwnerRestController.java")) == [
        ("GET", "/api/owners/{id}", "getOwner"),
        ("GET", "/api/owners/inline", "inline"),
        ("POST", "/api/owners", "create"),
    ]


def test_spring_inline_kotlin_mapping_names_its_own_function():
    assert _routes(_scan_jvm(KOTLIN_INLINE, "PetController.kt")) == [
        ("GET", "/v1/pets", "listPets"),
        ("DELETE", "/v1/pets/{id}", "deletePet"),
    ]


def test_spring_route_without_a_readable_declaration_is_kept_as_unknown():
    src = '@RestController\nclass A {\n  @GetMapping("/x")\n  <T> T weird\n}\n'
    assert _routes(_scan_jvm(src, "AController.java")) == [("GET", "/x", "unknown")]


def test_jaxrs_resource_routes():
    eps = _scan_jvm(JAXRS_RESOURCE, "OwnerResource.java")
    assert _routes(eps) == [
        ("GET", "/owners", "list"),
        ("GET", "/owners/{id}", "get"),
        ("POST", "/owners", "create"),
    ]
    assert {e["framework"] for e in eps} == {"jaxrs"}
    assert eps[1]["line"] == 8


def test_aspnet_attribute_routed_controller():
    eps = _scan_aspnet(ASPNET_CONTROLLER, "Controllers/WeatherForecastController.cs")
    assert _routes(eps) == [
        ("GET", "/api/WeatherForecast", "Get"),
        ("GET", "/api/WeatherForecast/{id:int}", "GetById"),
        ("POST", "/api/WeatherForecast/bulk", "CreateMany"),
        ("DELETE", "/admin/forecasts/{id}", "Delete"),
        ("PUT", "/api/WeatherForecast/{id}", "Update"),
    ]
    assert eps[0]["line"] == 11


def test_controller_and_resource_services_no_longer_scan_to_zero(tmp_path, monkeypatch):
    result, saved = _scan(tmp_path, monkeypatch, {
        "Program.cs": MINIMAL_API,
        "Controllers/WeatherForecastController.cs": ASPNET_CONTROLLER,
        "src/main/java/OwnerResource.java": JAXRS_RESOURCE,
    })
    assert result["count"] == 7 + 5 + 3
    assert {e["framework"] for e in saved["endpoints"]} == {"aspnet", "jaxrs"}


def test_non_server_languages_do_not_count_as_unsupported(tmp_path, monkeypatch):
    result, saved = _scan(tmp_path, monkeypatch, {
        "ext/speedups.c": "int add(int a, int b) { return a + b; }\n",
        "ext/fast.cpp": "int main() { return 0; }\n",
        "scripts/release.pl": "print 'ok';\n",
        "nvim/init.lua": "print('hi')\n",
        "mobile/lib/main.dart": "void main() {}\n",
    })
    assert result["count"] == 0
    assert saved["unsupported_languages"] == []


# ── #576 second review: wrong paths ────────────────────────────────────────────────────────────


def test_paths_without_a_leading_slash_get_one():
    jaxrs = ('@Path("owners")\npublic class OwnerResource {\n'
             '    @GET\n    @Path("{id}")\n    public Owner get(@PathParam("id") int id) { return null; }\n}\n')
    spring = ('@RestController\n@RequestMapping("api/owners")\npublic class OwnerController {\n'
              '    @GetMapping("{id}")\n    public Owner show() { return null; }\n'
              '    @GetMapping\n    public List<Owner> all() { return null; }\n}\n')
    minimal = 'var app = builder.Build();\nvar g = app.MapGroup("api");\napp.MapGet("items", ListItems);\n' \
              'g.MapPost("orders", Create);\n'
    assert _routes(_scan_jvm(jaxrs, "OwnerResource.java")) == [("GET", "/owners/{id}", "get")]
    assert _routes(_scan_jvm(spring, "OwnerController.java")) == [
        ("GET", "/api/owners/{id}", "show"), ("GET", "/api/owners", "all")]
    assert _routes(_scan_aspnet(minimal, "Program.cs")) == [
        ("GET", "/items", "ListItems"), ("POST", "/api/orders", "Create")]


def test_slashless_routes_link_to_callers():
    from intelligence.indexer.http_call_scanner import _path_matches
    src = '@Path("owners")\npublic class R {\n    @GET\n    @Path("{id}")\n    public Owner get() { return null; }\n}\n'
    (ep,) = _scan_jvm(src, "R.java")
    assert _path_matches("/owners/1", ep["path_pattern"])


SPRING_CONSTANTS = '''@RestController
@RequestMapping("/api")
public class OwnerController {
    @GetMapping(ApiPaths.OWNER_BY_ID)
    public Owner byId() { return null; }

    @GetMapping(BASE + "/x")
    public Owner x() { return null; }

    @GetMapping("/a" + "/b")
    public Owner ab() { return null; }

    @PostMapping(value = {"/one", Paths.TWO})
    public void both() { }
}

@RestController
@RequestMapping(ApiPaths.OWNERS)
class Other {
    @GetMapping("/{id}")
    public Owner get() { return null; }
}

@Path(Paths.PETS)
class PetResource {
    @GET
    public List<Pet> list() { return null; }
}
'''


def test_constant_paths_are_kept_visible_and_marked_unresolved():
    eps = _scan_jvm(SPRING_CONSTANTS, "OwnerController.java")
    got = [(e["method"], e["path_pattern"], e["function"], e.get("unresolved", False)) for e in eps]
    assert got == [
        ("GET", "/api/{ApiPaths.OWNER_BY_ID}", "byId", True),
        ("GET", "/api/{BASE}/x", "x", True),
        ("GET", "/api/a/b", "ab", False),
        ("POST", "/api/one", "both", False),
        ("POST", "/api/{Paths.TWO}", "both", True),
        ("GET", "/{ApiPaths.OWNERS}/{id}", "get", True),
        ("GET", "/{Paths.PETS}", "list", True),
    ]


def test_csharp_constant_templates_are_marked_unresolved():
    src = '''[ApiController]
[Route(ApiRoutes.Base)]
public class UsersController : ControllerBase
{
    [HttpGet(ApiRoutes.Get, Name = "GetUser")]
    public IActionResult Get(int id) => Ok();

    [HttpGet("/health")]
    public IActionResult Health() => Ok();

    [HttpPost("{id}", Order = 1)]
    public IActionResult Post(int id) => Ok();
}
'''
    eps = _scan_aspnet(src, "UsersController.cs")
    got = [(e["method"], e["path_pattern"], e.get("unresolved", False)) for e in eps]
    assert got == [
        ("GET", "/{ApiRoutes.Base}/{ApiRoutes.Get}", True),
        ("GET", "/health", False),  # an absolute template ignores the unresolved prefix
        ("POST", "/{ApiRoutes.Base}/{id}", True),
    ]


def test_unresolved_endpoints_are_not_linked():
    from intelligence.indexer.http_call_scanner import _endpoint_matches, _path_matches
    (ep,) = _scan_jvm('@RestController\nclass A {\n  @GetMapping("/api/" + ApiPaths.X)\n'
                      '  public Owner x() { return null; }\n}\n', "A.java")
    assert ep["path_pattern"] == "/api/{ApiPaths.X}" and ep["unresolved"] is True
    # "{ApiPaths.X}" reads as a path parameter, so it would match any call
    assert _path_matches("/api/anything", ep["path_pattern"])
    assert not _endpoint_matches("/api/anything", ep)
    assert _endpoint_matches("/api/1", {"path_pattern": "/api/{id}", "method": "GET"})


NESTED_CONTROLLER = '''[ApiController]
[Route("api/[controller]")]
public class UsersController : ControllerBase
{
    public class CreateRequest
    {
        public string Name { get; set; }
    }

    [HttpGet]
    [SwaggerOperation(Summary = "Get the class roster")]
    public IActionResult List() => Ok();

    [HttpGet("{id}")]
    public IActionResult Get(int id) => Ok();

    /* [HttpDelete] public IActionResult Gone() */
    [HttpPost]
    public IActionResult Create(CreateRequest body) { if (body == null) { return BadRequest(); } return Ok(); }
}

public class Other { }

[Route("admin")]
public class AdminController
{
    [HttpGet("stats")]
    public IActionResult Stats() => Ok();
}
'''


def test_nested_class_and_class_in_a_string_keep_the_controller_route():
    assert _routes(_scan_aspnet(NESTED_CONTROLLER, "UsersController.cs")) == [
        ("GET", "/api/Users", "List"),
        ("GET", "/api/Users/{id}", "Get"),
        ("POST", "/api/Users", "Create"),
        ("GET", "/admin/stats", "Stats"),
    ]


def test_route_only_action_answers_any_verb():
    src = '''[Route("api/[controller]")]
public class HomeController : Controller
{
    [Route("/error")]
    public IActionResult Error() => View();

    [Route("about")]
    [Route("info")]
    public IActionResult About() => View();
}
'''
    assert _routes(_scan_aspnet(src, "HomeController.cs")) == [
        ("ANY", "/error", "Error"),
        ("ANY", "/api/Home/about", "About"),
        ("ANY", "/api/Home/info", "About"),
    ]


def test_every_class_level_route_is_used():
    src = '''[ApiController]
[Route("api/[controller]")]
[Route("api/v{version:apiVersion}/[controller]")]
public class UsersController : ControllerBase
{
    [HttpGet("{id}")]
    public IActionResult Get(int id) => Ok();
}
'''
    assert _routes(_scan_aspnet(src, "UsersController.cs")) == [
        ("GET", "/api/Users/{id}", "Get"),
        ("GET", "/api/v{version:apiVersion}/Users/{id}", "Get"),
    ]


def test_action_token_drops_the_async_suffix():
    src = '''[Route("api/[controller]/[action]")]
public class UsersController : ControllerBase
{
    [HttpGet]
    public async Task<IActionResult> ListAsync() => Ok();
}
'''
    assert _routes(_scan_aspnet(src, "UsersController.cs")) == [("GET", "/api/Users/List", "ListAsync")]


# ── #576 third review ────────────────────────────────────────────────────


def _routes_resolved(endpoints):
    return [(e["method"], e["path_pattern"], e.get("unresolved", False)) for e in endpoints]


def test_csharp_strings_chars_and_comments_are_lexed_together():
    source = '''
[Route("api/files")]
public class FilesController : ControllerBase
{
    [HttpGet]
    public IActionResult List() { var accept = "*/*"; return Ok(); }

    [HttpGet("{id}")]
    public IActionResult Get(int id) { var url = "https://example.test/x"; return Ok(); }

    [HttpPost]
    public IActionResult Create() { var c = '}'; var d = '{'; return Ok(); }

    [HttpDelete("{id}")]
    public IActionResult Delete(int id) => Ok(@"C:\\tmp\\" + "}");
}

app.MapGet("/after", () => "/* not a comment");
app.MapPost("/last", Handler);
'''
    assert _routes_resolved(_scan_aspnet(source, "Files.cs")) == [
        ("GET", "/after", False),
        ("POST", "/last", False),
        ("GET", "/api/files", False),
        ("GET", "/api/files/{id}", False),
        ("POST", "/api/files", False),
        ("DELETE", "/api/files/{id}", False),
    ]


def test_minimal_api_paths_that_are_not_literals_are_unresolved():
    source = '''
var api = app
    .MapGroup("/api");
var items = api.MapGroup(ApiRoutes.Items);
app.MapGet("/items" + Suffix, List);
app.MapGet(ApiRoutes.Items, List);
items.MapGet("/{id}", Get);
api.MapPost("/orders", Create);
'''
    got = _routes_resolved(_scan_aspnet(source, "Program.cs"))
    assert got == [
        ("GET", "/items{Suffix}", True),
        ("GET", "/{ApiRoutes.Items}", True),
        ("GET", "/api/{ApiRoutes.Items}/{id}", True),
        ("POST", "/api/orders", False),
    ]


def test_controller_with_an_unknown_base_class_has_unresolved_routes():
    source = '''
public class OrdersController : ApiControllerBase
{
    [HttpGet("{id}")]
    public IActionResult Get(int id) => Ok();

    [HttpGet("/health")]
    public IActionResult Health() => Ok();
}
'''
    assert _routes_resolved(_scan_aspnet(source, "Orders.cs")) == [
        ("GET", "/{id}", True),
        ("GET", "/health", False),
    ]


def test_controller_inherits_route_of_a_base_class_in_the_same_file():
    source = '''
[Route("api/v1")]
public abstract class ApiControllerBase : ControllerBase
{
}

public class OrdersController : ApiControllerBase
{
    [HttpGet("orders")]
    public IActionResult List() => Ok();
}
'''
    assert _routes_resolved(_scan_aspnet(source, "Orders.cs")) == [("GET", "/api/v1/orders", False)]


def test_csharp_attribute_arguments_over_several_lines():
    source = '''
[Route(
    "api/reports")]
public class ReportsController : Controller
{
    [HttpGet(
        "{id}",
        Name = "GetReport")]
    public IActionResult Get(int id) => Ok();
}
'''
    assert _routes_resolved(_scan_aspnet(source, "Reports.cs")) == [("GET", "/api/reports/{id}", False)]


def test_spring_placeholders_and_kotlin_templates_are_unresolved():
    java = '''
@RestController
@RequestMapping("${api.base}/owners")
public class OwnerController {
    @GetMapping("/{id}")
    public Owner get(@PathVariable int id) { return null; }
}
'''
    kotlin = '''
@RestController
class PetController {
    @GetMapping("$BASE/pets")
    fun list(): List<Pet> = emptyList()

    @GetMapping("/price/\\$5")
    fun price(): String = ""
}
'''
    assert [(e["path_pattern"], e.get("unresolved", False)) for e in _scan_jvm(java, "O.java")] == [
        ("/${api.base}/owners/{id}", True)]
    got = [(e["path_pattern"], e.get("unresolved", False)) for e in _scan_jvm(kotlin, "P.kt")]
    assert got == [("/$BASE/pets", True), ("/price/\\$5", False)]


def test_feign_and_rest_clients_are_not_served_routes():
    source = '''
@FeignClient(name = "billing")
public interface BillingClient {
    @GetMapping("/invoices/{id}")
    Invoice get(@PathVariable int id);
}

@RegisterRestClient(configKey = "stock")
@Path("/stock")
public interface StockClient {
    @GET
    Stock get();
}

@RestController
public class InvoiceController {
    @GetMapping("/invoices")
    public List<Invoice> list() { return null; }
}
'''
    assert [(e["method"], e["path_pattern"]) for e in _scan_jvm(source, "C.java")] == [
        ("GET", "/invoices")]


def test_spring_bare_request_method_verbs():
    source = '''
import static org.springframework.web.bind.annotation.RequestMethod.POST;

@RestController
public class C {
    @RequestMapping(value = "/a", method = POST)
    public void a() {}

    @RequestMapping(value = "/b", method = {RequestMethod.PUT, PATCH})
    public void b() {}
}
'''
    assert [(e["method"], e["path_pattern"]) for e in _scan_jvm(source, "C.java")] == [
        ("POST", "/a"), ("PUT", "/b"), ("PATCH", "/b")]


def test_automapper_map_calls_are_not_routes():
    # #576 review: `_mapper.Map(dto, user)` is AutoMapper, not a catch-all route
    source = '''
public class UserService
{
    private readonly IMapper _mapper;
    public User Update(UserDto dto, User user)
    {
        _mapper.Map(dto, user);
        var copy = mapper.Map(user, typeof(UserDto));
        return user;
    }
}
app.Map("/health", () => "ok");
app.Map(HealthPath, Health);
'''
    assert _routes_resolved(_scan_aspnet(source, "UserService.cs")) == [
        ("ANY", "/health", False),
        ("ANY", "/{HealthPath}", True),
    ]


def test_conventionally_routed_mvc_actions_are_visible_but_unresolved():
    # #576 review: no [Route] on the class or the action means MapControllerRoute decides
    source = '''
public class ProductsController : Controller
{
    private readonly IStore _store;
    public ProductsController(IStore store) { _store = store; }

    public IActionResult Index() => View();

    [HttpPost]
    public async Task<IActionResult> EditAsync(int id, Product p) { return View(); }

    [NonAction]
    public string Helper() => "";

    private void Log() { }

    public static int Count() => 0;
}
'''
    assert _routes_resolved(_scan_aspnet(source, "ProductsController.cs")) == [
        ("ANY", "/Products/Index", True),
        ("POST", "/Products/Edit", True),
    ]


def test_route_group_builder_parameters_and_chained_groups():
    # #576 review: a RouteGroupBuilder parameter's prefix comes from the caller; a MapX
    # chained on MapGroup("/api") joins its prefix
    source = '''
public static class TodoApi
{
    public static RouteGroupBuilder MapTodosApi(this RouteGroupBuilder group)
    {
        group.MapGet("/", GetAll);
        group.MapPost("/{id}", Create);
        return group;
    }
}
app.MapGroup("/api").MapGet("/ping", Ping);
app.MapGroup("/v1")
   .MapGroup("/users")
   .MapDelete("/{id}", DeleteUser);
'''
    got = _routes_resolved(_scan_aspnet(source, "TodoApi.cs"))
    assert got == [
        ("GET", "/{group}/", True),
        ("POST", "/{group}/{id}", True),
        ("GET", "/api/ping", False),
        ("DELETE", "/v1/users/{id}", False),
    ]


def test_fluent_calls_around_map_group_keep_the_prefix():
    # #576 review: calls such as WithTags or NewVersionedApi add no prefix, so the
    # MapGroup prefix is found through them; a chain we cannot follow is unresolved
    source = '''
app.MapGroup("/api").WithTags("Items").MapGet("/{id}", Get);
app.MapGroup("/admin")
   .RequireAuthorization()
   .WithOpenApi()
   .MapPost("/users", CreateUser);
var v1 = app.NewVersionedApi().MapGroup("/api/todos");
v1.MapGet("/{id}", GetTodo);
var v2 = app.MapGroup("/v2").WithTags("Todos");
v2.MapDelete("/{id}", DeleteTodo);
GetGroup().MapGet("/{id}", Lost);
'''
    assert _routes_resolved(_scan_aspnet(source, "Program.cs")) == [
        ("GET", "/api/{id}", False),
        ("POST", "/admin/users", False),
        ("GET", "/api/todos/{id}", False),
        ("DELETE", "/v2/{id}", False),
        ("GET", "/{id}", True),
    ]


def test_conventional_controllers_skip_methods_that_are_not_actions():
    # #576 review: override methods and Dispose are not actions, and a plain class named
    # *Controller in a file without ASP.NET Core MVC is not a controller
    source = '''using Microsoft.AspNetCore.Mvc;

public class HomeController : Controller
{
    public IActionResult Index() => View();
    public override void OnActionExecuting(ActionExecutingContext context) { }
    public void Dispose() { }
}
'''
    assert _routes_resolved(_scan_aspnet(source, "HomeController.cs")) == [
        ("ANY", "/Home/Index", True),
    ]
    plain = '''
public class DeviceController
{
    public void TurnOn() { }
}
'''
    assert _scan_aspnet(plain, "DeviceController.cs") == []
    with_mvc = "using Microsoft.AspNetCore.Mvc;\n" + plain
    assert _routes_resolved(_scan_aspnet(with_mvc, "DeviceController.cs")) == [
        ("ANY", "/Device/TurnOn", True),
    ]
