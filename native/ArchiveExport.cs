using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Text;
using Siemens.Engineering;
using Siemens.Engineering.HW;
using Siemens.Engineering.HW.Features;
using Siemens.Engineering.SW;
using Siemens.Engineering.SW.Blocks;
using Siemens.Engineering.SW.Units;

internal sealed class ArchiveExport
{
#if TIA18
    private const int PortalVersion = 18;
#elif TIA19
    private const int PortalVersion = 19;
#elif TIA20
    private const int PortalVersion = 20;
#else
#error Define an exact TIA Portal major version.
#endif

    private readonly string workDirectory;
    private readonly StreamWriter manifest;
    private readonly HashSet<Device> visitedDevices = new HashSet<Device>();
    private int plcCount;
    private int blockCount;

    private ArchiveExport(string workDirectory, StreamWriter manifest)
    {
        this.workDirectory = workDirectory;
        this.manifest = manifest;
    }

    private static int Main(string[] args)
    {
        Console.OutputEncoding = new UTF8Encoding(false);
        if (args.Length != 3)
        {
            Console.Error.WriteLine("使用方法：ArchiveExport.exe <归档文件> <空工作目录> <Openness PublicAPI 目录>");
            return 64;
        }

        try
        {
            var archive = new FileInfo(Path.GetFullPath(args[0]));
            string work = Path.GetFullPath(args[1]);
            string api = Path.GetFullPath(args[2]);
            if (!archive.Exists || !archive.Extension.Equals(".zap" + PortalVersion, StringComparison.OrdinalIgnoreCase))
                throw new ArgumentException("归档文件不存在，或归档版本与导出程序不匹配。");
            string dll = Path.Combine(api, "Siemens.Engineering.dll");
            if (!File.Exists(dll) || AssemblyName.GetAssemblyName(dll).Version.Major != PortalVersion)
                throw new ArgumentException("需要 TIA Portal V" + PortalVersion + " 对应的 Openness API。");
            if (Directory.Exists(work) && Directory.GetFileSystemEntries(work).Length != 0)
                throw new ArgumentException("归档工作目录必须为空。");
            Directory.CreateDirectory(work);

            string installation = Directory.GetParent(api).Parent.FullName;
            string bin = Path.Combine(installation, "Bin");
            AppDomain.CurrentDomain.AssemblyResolve += delegate(object sender, ResolveEventArgs request)
            {
                string assemblyName = new AssemblyName(request.Name).Name;
                if (!assemblyName.StartsWith("Siemens.", StringComparison.Ordinal))
                    return null;
                string name = assemblyName + ".dll";
                foreach (string directory in new[] { api, bin })
                {
                    string file = Path.Combine(directory, name);
                    if (File.Exists(file))
                        return Assembly.LoadFrom(file);
                }
                return null;
            };

            using (var writer = new StreamWriter(Path.Combine(work, "manifest.tsv"), false, new UTF8Encoding(true)))
            {
                writer.AutoFlush = true;
                writer.WriteLine("status\tplc\tgroup\tblock\tlanguage\tfile\tdetail");
                var exporter = new ArchiveExport(work, writer);
                try
                {
                    exporter.Run(archive);
                    return 0;
                }
                catch (Exception error)
                {
                    exporter.Record("fatal", "", "", "", "", "", Explain(error));
                    Console.Error.WriteLine(Explain(error));
                    return 1;
                }
            }
        }
        catch (Exception error)
        {
            Console.Error.WriteLine(Explain(error));
            return 1;
        }
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    private void Run(FileInfo archive)
    {
        var retrieved = new DirectoryInfo(Path.Combine(workDirectory, "retrieved"));
        retrieved.Create();
        using (var portal = new TiaPortal(TiaPortalMode.WithoutUserInterface))
        {
            Console.WriteLine("已启动独立的 TIA Portal V" + PortalVersion + "。");
            var project = portal.Projects.Retrieve(archive, retrieved);
            try
            {
                foreach (DeviceUserGroup group in project.DeviceGroups)
                    VisitDevices(group, "");
                foreach (Device device in project.UngroupedDevicesGroup.Devices)
                    VisitDevice(device, "");
                foreach (Device device in project.Devices)
                    VisitDevice(device, "");
                if (plcCount == 0)
                    Record("failed", "", "", "", "", "", "归档中未发现可访问的 PLC 软件。");
            }
            finally
            {
                project.Close();
            }
        }
    }

    private void VisitDevices(DeviceUserGroup group, string parent)
    {
        string location = Join(parent, group.Name);
        try
        {
            foreach (Device device in group.Devices)
                VisitDevice(device, location);
            foreach (DeviceUserGroup child in group.Groups)
                VisitDevices(child, location);
        }
        catch (EngineeringException error)
        {
            Record("failed", "", location, "", "", "", Explain(error));
        }
    }

    private void VisitDevice(Device device, string group)
    {
        if (!visitedDevices.Add(device))
            return;
        string location = Join(group, device.Name);
        try
        {
            foreach (DeviceItem item in device.DeviceItems)
                VisitItem(item, location);
        }
        catch (EngineeringException error)
        {
            Record("failed", "", location, "", "", "", Explain(error));
        }
    }

    private void VisitItem(DeviceItem item, string parent)
    {
        string location = Join(parent, item.Name);
        try
        {
            SoftwareContainer container = item.GetService<SoftwareContainer>();
            PlcSoftware software = container == null ? null : container.Software as PlcSoftware;
            if (software != null)
                VisitPlc(software, location);
        }
        catch (EngineeringException error)
        {
            Record("failed", location, "", "", "", "", Explain(error));
        }
        foreach (DeviceItem child in item.DeviceItems)
            VisitItem(child, location);
    }

    private void VisitPlc(PlcSoftware plc, string devicePath)
    {
        string name = Join(devicePath, plc.Name);
        string directory = "exports/plc" + (++plcCount).ToString("D4");
        Directory.CreateDirectory(Path.Combine(workDirectory, directory));
        Record("plc", name, "", "", "", directory, "");
        VisitBlocks(plc.BlockGroup, name, "", directory);

        try
        {
            PlcUnitProvider provider = plc.GetService<PlcUnitProvider>();
            if (provider == null)
                return;
            foreach (PlcUnit unit in provider.UnitGroup.Units)
                VisitBlocks(unit.BlockGroup, name, "软件单元/" + unit.Name, directory);
            if (provider.UnitGroup.SafetyUnits.Count > 0)
                Record("failed", name, "安全软件单元", "", "", "", "安全软件单元未纳入普通程序检查。");
        }
        catch (EngineeringException error)
        {
            Record("failed", name, "软件单元", "", "", "", Explain(error));
        }
    }

    private void VisitBlocks(PlcBlockGroup group, string plc, string location, string directory)
    {
        try
        {
            foreach (PlcBlock block in group.Blocks)
                ExportBlock(block, plc, location, directory);
            foreach (PlcBlockGroup child in group.Groups)
                VisitBlocks(child, plc, Join(location, child.Name), directory);
        }
        catch (EngineeringException error)
        {
            Record("failed", plc, location, "", "", "", Explain(error));
        }
    }

    private void ExportBlock(PlcBlock block, string plc, string group, string directory)
    {
        string name = "";
        string language = "";
        string relativePath = directory + "/" + (++blockCount).ToString("D7") + ".xml";
        var output = new FileInfo(Path.Combine(workDirectory, relativePath));
        try
        {
            name = block.Name;
            language = block.ProgrammingLanguage.ToString();
            if (block.IsKnowHowProtected)
            {
                Record("failed", plc, group, name, language, "", "受 Know-How 保护，程序正文未读取。");
                return;
            }
            block.Export(output, ExportOptions.WithDefaults | ExportOptions.WithReadOnly);
            if (!output.Exists || output.Length == 0)
                throw new IOException("Openness 没有生成可读取的 XML。");
            Record("exported", plc, group, name, language, relativePath, "");
        }
        catch (Exception error)
        {
            // Only the manifest marks complete exports. A partial output is never analyzed.
            Record("failed", plc, group, name, language, "", Explain(error));
        }
    }

    private void Record(string status, string plc, string group, string block, string language, string file, string detail)
    {
        var values = new[] { status, plc, group, block, language, file, detail };
        for (int index = 0; index < values.Length; index++)
            values[index] = (values[index] ?? "").Replace('\t', ' ').Replace('\r', ' ').Replace('\n', ' ').Replace('"', '＂');
        manifest.WriteLine(string.Join("\t", values));
    }

    private static string Join(string parent, string child)
    {
        if (string.IsNullOrEmpty(parent) || parent.EndsWith("/" + child, StringComparison.Ordinal) || parent == child)
            return string.IsNullOrEmpty(parent) ? child : parent;
        return parent + "/" + child;
    }

    private static string Explain(Exception error)
    {
        var messages = new List<string>();
        for (Exception cause = error; cause != null; cause = cause.InnerException)
            if (messages.Count == 0 || messages[messages.Count - 1] != cause.Message)
                messages.Add(cause.Message);
        return string.Join(" | ", messages.ToArray());
    }
}
