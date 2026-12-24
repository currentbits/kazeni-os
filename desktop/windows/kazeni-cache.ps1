# Kazeni cache helper for Windows CI guests (Windows PowerShell 5.1).
#
# The host copies this file into a disposable guest and calls it with an action and an index only.
# It packs the cached paths of a job into an archive on a raw disk, or unpacks one. The archive is
# a Deflate stream of simple records and is only ever read by this file. Win32 calls are used
# directly so that paths longer than 260 characters work.
param(
    [Parameter(Mandatory = $true, Position = 0)][ValidateSet('restore', 'save')][string]$Action,
    [Parameter(Mandatory = $true, Position = 1)][ValidateRange(0, 7)][int]$Index
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.IO.Compression;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using Microsoft.Win32.SafeHandles;

public class KazeniRefused : Exception { public KazeniRefused(string message) : base(message) { } }

public static class Native {
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct FindData {
        public uint Attributes;
        public uint CreatedLow, CreatedHigh, AccessedLow, AccessedHigh, WrittenLow, WrittenHigh;
        public uint SizeHigh, SizeLow, Reserved0, Reserved1;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string Name;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 14)] public string ShortName;
    }
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern SafeFileHandle CreateFileW(string name, uint access, uint share, IntPtr security, uint mode, uint flags, IntPtr template);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool ReadFile(SafeFileHandle file, IntPtr buffer, int count, out int done, IntPtr overlapped);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool WriteFile(SafeFileHandle file, IntPtr buffer, int count, out int done, IntPtr overlapped);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool SetFilePointerEx(SafeFileHandle file, long distance, IntPtr position, uint method);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool FlushFileBuffers(SafeFileHandle file);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern uint GetFileAttributesW(string name);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool SetFileAttributesW(string name, uint attributes);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool CreateDirectoryW(string name, IntPtr security);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool RemoveDirectoryW(string name);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool DeleteFileW(string name);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool MoveFileExW(string source, string target, uint flags);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern byte CreateSymbolicLinkW(string link, string target, uint flags);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern IntPtr FindFirstFileW(string name, out FindData data);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool FindNextFileW(IntPtr handle, out FindData data);
    [DllImport("kernel32.dll")]
    public static extern bool FindClose(IntPtr handle);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool SetFileTime(SafeFileHandle file, IntPtr created, IntPtr accessed, ref long written);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool DeviceIoControl(SafeFileHandle device, uint code, IntPtr input, int inputSize, byte[] output, int outputSize, out int done, IntPtr overlapped);
}

// Sequential access to part of a raw disk. Windows only moves whole sectors.
public class DiskStream : Stream {
    public const int Block = 1048576;
    const int Sector = 4096;
    readonly SafeFileHandle disk;
    readonly bool writing;
    readonly long limit;
    readonly byte[] block = new byte[Block];
    readonly IntPtr memory = Marshal.AllocHGlobal(Block);
    // The default class of .NET Framework is slow managed code.
    readonly SHA256 hash = SHA256.Create("System.Security.Cryptography.SHA256CryptoServiceProvider") ?? SHA256.Create();
    int used, available;
    public long Total;

    public DiskStream(SafeFileHandle disk, long offset, long limit, bool writing) {
        this.disk = disk; this.limit = limit; this.writing = writing;
        if (!Native.SetFilePointerEx(disk, offset, IntPtr.Zero, 0)) throw new Win32Exception();
    }
    public override bool CanRead { get { return !writing; } }
    public override bool CanWrite { get { return writing; } }
    public override bool CanSeek { get { return false; } }
    public override long Length { get { throw new NotSupportedException(); } }
    public override long Position { get { return Total; } set { throw new NotSupportedException(); } }
    public override long Seek(long offset, SeekOrigin origin) { throw new NotSupportedException(); }
    public override void SetLength(long value) { throw new NotSupportedException(); }
    public override void Flush() { }

    public override int Read(byte[] buffer, int offset, int count) {
        if (used == available) {
            int wanted = (int)Math.Min(Block, limit - Total), done;
            if (wanted == 0) return 0;
            int sectors = (wanted + Sector - 1) / Sector * Sector;
            if (!Native.ReadFile(disk, memory, sectors, out done, IntPtr.Zero)) throw new Win32Exception();
            if (done != sectors) throw new EndOfStreamException();
            Marshal.Copy(memory, block, 0, wanted);
            hash.TransformBlock(block, 0, wanted, null, 0);
            used = 0; available = wanted; Total += wanted;
        }
        int size = Math.Min(count, available - used);
        Buffer.BlockCopy(block, used, buffer, offset, size);
        used += size;
        return size;
    }

    void Send() {
        int sectors = (used + Sector - 1) / Sector * Sector, done;
        Array.Clear(block, used, sectors - used);
        hash.TransformBlock(block, 0, used, null, 0);
        Marshal.Copy(block, 0, memory, sectors);
        if (!Native.WriteFile(disk, memory, sectors, out done, IntPtr.Zero)) throw new Win32Exception();
        if (done != sectors) throw new IOException("Incomplete write");
        used = 0;
    }

    public override void Write(byte[] buffer, int offset, int count) {
        if (Total + count > limit) throw new KazeniRefused("The new entry is larger than " + limit / 1048576 + " MiB");
        Total += count;
        while (count > 0) {
            int size = Math.Min(count, Block - used);
            Buffer.BlockCopy(buffer, offset, block, used, size);
            used += size; offset += size; count -= size;
            if (used == Block) Send();
        }
    }

    public string Finish() {
        if (writing) {
            if (used > 0) Send();
            if (!Native.FlushFileBuffers(disk)) throw new Win32Exception();
        }
        hash.TransformFinalBlock(block, 0, 0);
        return BitConverter.ToString(hash.Hash).Replace("-", "").ToLowerInvariant();
    }
}

public class KazeniCache {
    const uint Missing = 0xffffffff, ReadOnly = 1, Folder = 0x10, Archive = 0x20, Reparse = 0x400, Kept = 0x27;
    const uint Backup = 0x02000000, OpenLink = 0x00200000;
    static readonly Encoding Text = new UTF8Encoding(false, true);
    readonly byte[] buffer = new byte[1048576];

    public int Files, Present;

    static Exception Error() {
        int code = Marshal.GetLastWin32Error();
        if (code == 112 || code == 39) return new KazeniRefused("The guest ran out of disk space");
        return new KazeniRefused("Windows reported: " + new Win32Exception(code).Message.Trim());
    }
    static string Long(string path) { return @"\\?\" + path; }
    static uint Attributes(string path) {
        uint value = Native.GetFileAttributesW(Long(path));
        if (value == Missing) {
            int code = Marshal.GetLastWin32Error();
            if (code != 2 && code != 3) throw Error();
        }
        return value;
    }
    static bool Plain(uint attributes) {
        return attributes != Missing && (attributes & Folder) != 0 && (attributes & Reparse) == 0;
    }

    // The host marks the first block of each disk. Windows may still be starting them.
    static SafeFileHandle OpenDisk(string name, bool writing) {
        byte[] expected = Encoding.ASCII.GetBytes("KAZENI-CACHE 1 " + name + "\n");
        IntPtr memory = Marshal.AllocHGlobal(4096);
        byte[] found = new byte[expected.Length];
        for (int attempt = 0; attempt < 60; attempt++) {
            for (int number = 0; number < 32; number++) {
                SafeFileHandle disk = Native.CreateFileW(@"\\.\PhysicalDrive" + number, writing ? 0xC0000000 : 0x80000000, 3,
                                                         IntPtr.Zero, 3, 0, IntPtr.Zero);
                int done;
                if (!disk.IsInvalid && Native.ReadFile(disk, memory, 4096, out done, IntPtr.Zero) && done == 4096) {
                    Marshal.Copy(memory, found, 0, found.Length);
                    bool same = true;
                    for (int i = 0; i < found.Length; i++) same &= found[i] == expected[i];
                    if (same) return disk;
                }
                disk.Dispose();
            }
            Thread.Sleep(1000);
        }
        throw new KazeniRefused("Windows did not find the cache disk");
    }

    // Return the target of a cache path. No part of it may be a link or junction.
    static string Locate(string root, string path) {
        string current = root;
        foreach (string part in path.Split('/')) {
            if (part == "" || part == "." || part == ".." || part.IndexOfAny(@"\:*?""<>|".ToCharArray()) >= 0)
                throw new KazeniRefused("Unsafe cache path");
            current += "\\" + part;
            uint attributes = Attributes(current);
            if (attributes != Missing && (attributes & Reparse) != 0)
                throw new KazeniRefused("The path " + path + " follows a link");
        }
        return current;
    }

    static List<Native.FindData> List(string path) {
        List<Native.FindData> found = new List<Native.FindData>();
        Native.FindData data;
        IntPtr handle = Native.FindFirstFileW(Long(path) + "\\*", out data);
        if (handle == new IntPtr(-1)) throw Error();
        try {
            do { if (data.Name != "." && data.Name != "..") found.Add(data); } while (Native.FindNextFileW(handle, out data));
            if (Marshal.GetLastWin32Error() != 18) throw Error();
        } finally { Native.FindClose(handle); }
        return found;
    }

    static string ReadLink(string path) {
        using (SafeFileHandle link = Native.CreateFileW(Long(path), 0, 7, IntPtr.Zero, 3, Backup | OpenLink, IntPtr.Zero)) {
            byte[] data = new byte[16384];
            int done;
            if (link.IsInvalid || !Native.DeviceIoControl(link, 0x900A8, IntPtr.Zero, 0, data, data.Length, out done, IntPtr.Zero))
                throw Error();
            uint tag = BitConverter.ToUInt32(data, 0);
            if (tag != 0xA000000C && tag != 0xA0000003) return null;
            int names = tag == 0xA000000C ? 20 : 16;
            string target = Encoding.Unicode.GetString(data, names + BitConverter.ToUInt16(data, 8), BitConverter.ToUInt16(data, 10));
            return target.StartsWith(@"\??\") ? target.Substring(4) : target;
        }
    }

    // Save ------------------------------------------------------------------

    void Pack(BinaryWriter output, string path, string name, uint attributes) {
        if ((attributes & Reparse) != 0) {
            string target = ReadLink(path);
            if (target == null) return;
            output.Write((byte)3); output.Write(name); output.Write((attributes & Folder) != 0); output.Write(target);
            Files++;
        } else if ((attributes & Folder) != 0) {
            output.Write((byte)1); output.Write(name);
            foreach (Native.FindData entry in List(path)) Pack(output, path + "\\" + entry.Name, name + "\\" + entry.Name, entry.Attributes);
        } else {
            using (SafeFileHandle handle = Native.CreateFileW(Long(path), 0x80000000, 7, IntPtr.Zero, 3, 0x08000000, IntPtr.Zero)) {
                if (handle.IsInvalid) throw Error();
                using (FileStream source = new FileStream(handle, FileAccess.Read, 4096)) {
                    long left = source.Length;
                    output.Write((byte)2); output.Write(name); output.Write(attributes & Kept);
                    output.Write(Modified(path)); output.Write(left);
                    while (left > 0) {
                        int count = source.Read(buffer, 0, (int)Math.Min(buffer.Length, left));
                        if (count == 0) throw new KazeniRefused("A file changed while it was saved");
                        output.Write(buffer, 0, count);
                        left -= count;
                    }
                }
            }
            Files++;
        }
    }
    static long Modified(string path) {
        Native.FindData data;
        IntPtr handle = Native.FindFirstFileW(Long(path), out data);
        if (handle == new IntPtr(-1)) throw Error();
        Native.FindClose(handle);
        return ((long)data.WrittenHigh << 32) | data.WrittenLow;
    }

    public static string Save(string[] roots, string[] paths, long offset, long limit) {
        KazeniCache cache = new KazeniCache();
        List<int> found = new List<int>();
        string[] targets = new string[paths.Length];
        for (int i = 0; i < paths.Length; i++) {
            targets[i] = Locate(roots[i], paths[i]);
            if (Attributes(targets[i]) != Missing) found.Add(i);
        }
        if (found.Count == 0) throw new KazeniRefused("None of the paths exist");
        using (SafeFileHandle disk = OpenDisk("save", true)) {
            DiskStream stream = new DiskStream(disk, offset, limit, true);
            using (DeflateStream packed = new DeflateStream(stream, CompressionLevel.Fastest, true))
            using (BufferedStream buffered = new BufferedStream(packed, 262144))
            using (BinaryWriter output = new BinaryWriter(buffered, Text)) {
                foreach (int i in found) cache.Pack(output, targets[i], i.ToString(), Attributes(targets[i]));
                output.Write((byte)0);
            }
            string digest = stream.Finish();
            return stream.Total + " " + digest;
        }
    }

    // Restore ---------------------------------------------------------------

    class Link { public string Path, Target; public bool Folder; }

    // Everything goes to a new directory first. Links come last, so no file is written through one.
    void Unpack(BinaryReader input, string stage, int count) {
        List<Link> links = new List<Link>();
        while (true) {
            byte kind = input.ReadByte();
            if (kind == 0) break;
            string name = input.ReadString();
            string[] parts = name.Split('\\');
            int number;
            if (!int.TryParse(parts[0], out number) || number < 0 || number >= count || parts[0] != number.ToString())
                throw new InvalidDataException();
            for (int i = 1; i < parts.Length; i++)
                if (parts[i] == "" || parts[i] == "." || parts[i] == ".." || parts[i].IndexOfAny("/:*?\"<>|".ToCharArray()) >= 0)
                    throw new InvalidDataException();
            string path = stage + "\\" + name;
            if (kind == 1) {
                if (!Native.CreateDirectoryW(Long(path), IntPtr.Zero)) throw Error();
            } else if (kind == 2) {
                uint attributes = input.ReadUInt32() & Kept;
                long modified = input.ReadInt64(), left = input.ReadInt64();
                if (left < 0) throw new InvalidDataException();
                using (SafeFileHandle handle = Native.CreateFileW(Long(path), 0x40000000, 0, IntPtr.Zero, 1, 0, IntPtr.Zero)) {
                    if (handle.IsInvalid) throw Error();
                    using (FileStream target = new FileStream(handle, FileAccess.Write, 4096)) {
                        while (left > 0) {
                            int size = input.Read(buffer, 0, (int)Math.Min(buffer.Length, left));
                            if (size == 0) throw new EndOfStreamException();
                            target.Write(buffer, 0, size);
                            left -= size;
                        }
                        target.Flush();
                        Native.SetFileTime(handle, IntPtr.Zero, IntPtr.Zero, ref modified);
                    }
                }
                if ((attributes & ~Archive) != 0) Native.SetFileAttributesW(Long(path), attributes);
                Files++;
            } else if (kind == 3) {
                links.Add(new Link { Path = path, Folder = input.ReadBoolean(), Target = input.ReadString() });
            } else throw new InvalidDataException();
        }
        foreach (Link link in links) {
            if (Native.CreateSymbolicLinkW(Long(link.Path), link.Target, link.Folder ? 1u : 0u) == 0) throw Error();
            Files++;
        }
    }

    // Move a staged tree into place. A file that already exists always wins.
    void Merge(string source, string target) {
        uint present = Attributes(target);
        if (present == Missing) {
            if (!Native.MoveFileExW(Long(source), Long(target), 0)) throw Error();
        } else if (Plain(present) && Plain(Attributes(source))) {
            foreach (Native.FindData entry in List(source)) Merge(source + "\\" + entry.Name, target + "\\" + entry.Name);
        } else Present++;
    }

    static void Delete(string path) {
        uint attributes = Attributes(path);
        if (attributes == Missing) return;
        if (Plain(attributes)) foreach (Native.FindData entry in List(path)) Delete(path + "\\" + entry.Name);
        if ((attributes & Folder) != 0) Native.RemoveDirectoryW(Long(path));
        else {
            if ((attributes & ReadOnly) != 0) Native.SetFileAttributesW(Long(path), 0x80);
            Native.DeleteFileW(Long(path));
        }
    }

    public static string Restore(string[] roots, string[] paths, string stage, string name, long offset, long size, string sha256) {
        KazeniCache cache = new KazeniCache();
        string[] targets = new string[paths.Length];
        for (int i = 0; i < paths.Length; i++) targets[i] = Locate(roots[i], paths[i]);
        try {
            if (!Native.CreateDirectoryW(Long(stage), IntPtr.Zero)) throw Error();
            using (SafeFileHandle disk = OpenDisk(name, false)) {
                DiskStream stream = new DiskStream(disk, offset, size, false);
                using (DeflateStream packed = new DeflateStream(stream, CompressionMode.Decompress, true))
                using (BinaryReader input = new BinaryReader(new BufferedStream(packed, 262144), Text))
                    cache.Unpack(input, stage, paths.Length);
                while (stream.Read(cache.buffer, 0, cache.buffer.Length) > 0) { }
                if (stream.Finish() != sha256) throw new KazeniRefused("The archive does not match its digest");
            }
            for (int i = 0; i < paths.Length; i++) {
                if (Attributes(stage + "\\" + i) == Missing) continue;
                int end = targets[i].LastIndexOf('\\');
                for (int at = targets[i].IndexOf('\\', 3); at > 0 && at <= end; at = targets[i].IndexOf('\\', at + 1))
                    if (Attributes(targets[i].Substring(0, at)) == Missing
                            && !Native.CreateDirectoryW(Long(targets[i].Substring(0, at)), IntPtr.Zero)) throw Error();
                cache.Merge(stage + "\\" + i, targets[i]);
            }
        } finally { Delete(stage); }
        return cache.Files + " " + cache.Present;
    }
}
'@

try {
    $spec = [System.IO.File]::ReadAllText("C:\kazeni-ci\in\cache-$Index.json") | ConvertFrom-Json
    $paths = @($spec.paths | ForEach-Object { if ($_.StartsWith('~/')) { $_.Substring(2) } else { $_ } })
    $roots = @($spec.paths | ForEach-Object { if ($_.StartsWith('~/')) { $env:USERPROFILE } else { 'C:\kazeni-ci\src' } })
    if ($Action -eq 'restore') {
        $result = [KazeniCache]::Restore($roots, $paths, "C:\kazeni-ci\cache-$Index", $spec.name, $spec.offset, $spec.size, $spec.sha256)
    } else {
        $result = [KazeniCache]::Save($roots, $paths, $spec.offset, $spec.limit)
    }
    [Console]::Out.WriteLine('KAZENI-CACHE ' + $result)
} catch {
    $cause = $_.Exception
    while ($null -ne $cause.InnerException) { $cause = $cause.InnerException }
    if ($cause -is [KazeniRefused]) { $message = $cause.Message }
    else { $message = 'The archive could not be processed (' + $cause.GetType().Name + ')' }
    [Console]::Out.WriteLine('KAZENI-ERROR ' + $message)
    exit 3
}
exit 0
