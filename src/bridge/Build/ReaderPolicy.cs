// 构建期工具：只处理已校验归档中的 1.8.1，不按 IL 偏移或字符串字节定位。
using Mono.Cecil;
using Mono.Cecil.Cil;

var path = Path.Combine(args.Single(), "AnimeStudio.dll");
using var reader = AssemblyDefinition.ReadAssembly(path, new ReaderParameters { InMemory = true });
using var bridge = AssemblyDefinition.ReadAssembly(Path.Combine(args[0], "GameArkive.Bridge.dll"));
var module = reader.MainModule;
if (reader.Name.Name != "AnimeStudio" || reader.Name.Version != new Version(1, 8, 1, 0) ||
    reader.Name.HasPublicKey || module.Attributes.HasFlag(ModuleAttributes.StrongNameSigned))
    throw new InvalidDataException($"需要重新审计读取器：{reader.FullName}");

var policy = bridge.MainModule.GetType("GameArkive.Bridge.ReaderIo");
var keys = "System.Collections.Generic.List`1<System.Collections.Generic.List`1<System.String>>";
var cn = module.GetType("AnimeStudio.UnityCNManager");
var init = Method(cn, "System.Void .cctor()");
var listCtor = (MethodReference)init.Body.Instructions.Single(i =>
    i.OpCode == OpCodes.Newobj && ((MethodReference)i.Operand).DeclaringType.FullName == keys).Operand;
var baseData = cn.Fields.Single(f => f.IsStatic && f.Name == "baseData" && f.FieldType.FullName == keys);
var stored = cn.Fields.Single(f => f.IsStatic && f.Name == "storedData" && f.FieldType.FullName == keys);

// 清空内置表，禁用配置文件读写；游戏注册只取名称，不从表加载密钥。
var il = Reset(init);
il.Emit(OpCodes.Newobj, listCtor);
il.Emit(OpCodes.Stsfld, baseData);
il.Emit(OpCodes.Ret);
foreach (var name in new[] { "ReadJson", "ResetJson" })
{
    il = Reset(Method(cn, $"{keys} {name}()"));
    il.Emit(OpCodes.Ldsfld, baseData);
    il.Emit(OpCodes.Ret);
}
il = Reset(Method(cn, $"System.Void SetKeys({keys})"));
il.Emit(OpCodes.Ldarg_0);
il.Emit(OpCodes.Stsfld, stored);
il.Emit(OpCodes.Ret);
Redirect(Method(module.GetType("AnimeStudio.GameManager"), "System.Void LoadGames()"),
    OpCodes.Call, $"{keys} AnimeStudio.UnityCNManager::ReadJson()", $"{keys} ProfileNames()");

const string streamArgs = "(System.String,System.IO.FileMode,System.IO.FileAccess,System.IO.FileShare,System.Int32,System.IO.FileOptions)";
foreach (var name in new[] { "BundleFile", "MhyFile", "Blb3File", "HygFile", "VFSFile" })
{
    var container = module.GetType("AnimeStudio." + name);
    Redirect(Method(container, "System.IO.Stream CreateBlocksStream(System.String)"),
        OpCodes.Newobj, "System.Void System.IO.FileStream::.ctor" + streamArgs,
        "System.IO.FileStream CreateSpill" + streamArgs);
    Redirect(Method(container, "System.Void ReadFiles(System.IO.Stream,System.String)"),
        OpCodes.Call, "System.IO.DirectoryInfo System.IO.Directory::CreateDirectory(System.String)",
        "System.IO.DirectoryInfo RejectLargeNode(System.String)");
}

reader.Write(path + ".stage");
File.Move(path + ".stage", path, overwrite: true);
Console.WriteLine("AnimeStudio 1.8.1: UnityCN disabled, 5 spill and 5 large-node calls isolated.");

static MethodDefinition Method(TypeDefinition type, string signature)
{
    var expected = signature.Insert(signature.IndexOf(' ') + 1, type.FullName + "::");
    return type.Methods.Single(m => m.FullName == expected);
}

static ILProcessor Reset(MethodDefinition method)
{
    method.Body = new MethodBody(method);
    return method.Body.GetILProcessor();
}

void Redirect(MethodDefinition caller, OpCode opcode, string original, string replacement)
{
    var target = Method(policy, replacement);
    if (!target.IsStatic || !target.IsPublic) throw new InvalidDataException(replacement);
    var call = caller.Body.Instructions.Single(i =>
        i.OpCode == opcode && i.Operand is MethodReference m && m.FullName == original);
    call.OpCode = OpCodes.Call;
    call.Operand = module.ImportReference(target);
}
